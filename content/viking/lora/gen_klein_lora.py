#!/usr/bin/env python3
"""Generate Viking portraits with FLUX.2 klein 4B (distilled, 4 steps) + personal LoRA on a local NVIDIA GPU.

  python gen_klein_lora.py --lora output/rgnrr_klein4b_v1/rgnrr_klein4b_v1.safetensors --out renders --seeds 4
Then 4K: python ../pipeline.py finish renders/*.png --out final4k   (SR x4 + GPEN-1024 + skin + grain)

Default mode is for a 16 GB RAM Windows box: prompts are encoded first with the text encoder alone, then the
encoder is freed and the transformer goes to the GPU. Weights are read file by file straight to the GPU
(safetensors mmap on Windows charges the whole file to commit and crashes). --offload = stock diffusers path.
"""
import argparse
import gc
import json
import struct
from pathlib import Path

import torch
from diffusers import Flux2KleinPipeline

REPO = "black-forest-labs/FLUX.2-klein-4B"
STYLE = ("Editorial magazine portrait photograph, shot on Hasselblad X2D, 90mm f/2, professional cinematic "
         "lighting, natural skin texture with visible pores, tack-sharp eyes, photorealistic, subtle film grain.")
SCENES = json.loads((Path(__file__).resolve().parent.parent / "scenes.json").read_text(encoding="utf-8"))
DT = {"BF16": torch.bfloat16, "F16": torch.float16, "F32": torch.float32, "F8_E4M3": torch.float8_e4m3fn,
      "I64": torch.int64, "I32": torch.int32, "U8": torch.uint8}


def stream_load(path, device, dtype=None):
    """Sequential reads, one tensor in RAM at a time, no mmap."""
    out = {}
    with open(path, "rb", buffering=0) as f:
        n = struct.unpack("<Q", f.read(8))[0]
        header = json.loads(f.read(n))
        base = 8 + n
        items = sorted(((k, v) for k, v in header.items() if k != "__metadata__"),
                       key=lambda kv: kv[1]["data_offsets"][0])
        for k, v in items:
            a, b = v["data_offsets"]
            f.seek(base + a)
            buf = bytearray(b - a)
            f.readinto(buf)
            t = torch.frombuffer(buf, dtype=DT[v["dtype"]]).reshape(v["shape"]) if b > a \
                else torch.empty(v["shape"], dtype=DT[v["dtype"]])
            t = t.to(device)
            out[k] = t.to(dtype) if dtype is not None and t.is_floating_point() else t
            del buf
    return out


def build(make, folder, device, dtype):
    """make(): constructs the empty model from its config; weights are streamed in afterwards."""
    from accelerate import init_empty_weights
    with init_empty_weights(include_buffers=False):  # params on meta, buffers (rotary etc.) real
        m = make()
    sd = {}
    for f in sorted(Path(folder).glob("*.safetensors")):
        sd.update(stream_load(f, device, dtype))
    missing, unexpected = m.load_state_dict(sd, strict=False, assign=True)
    del sd
    if getattr(getattr(m, "config", None), "tie_word_embeddings", False):
        m.tie_weights()
    missing = [k for k in missing if not k.endswith("lm_head.weight")]
    if missing or unexpected:
        raise RuntimeError(f"{folder}: missing {missing[:5]} unexpected {unexpected[:5]}")
    return m.to(device, dtype).eval().requires_grad_(False)


def prompt_for(a, name):
    return f"photo of {a.trigger} man, {a.look}. {SCENES[name]['prompt']} {a.extra} {STYLE}"


def run_lowmem(a, out):
    from huggingface_hub import snapshot_download
    from transformers import AutoConfig, AutoTokenizer, Qwen3ForCausalLM
    from diffusers import AutoencoderKLFlux2, Flux2Transformer2DModel, FlowMatchEulerDiscreteScheduler

    root = Path(snapshot_download(REPO, allow_patterns=["*/*"]))  # model folders only, no readme/previews
    dev, dt = "cuda:0", torch.bfloat16

    # 1) text encoder alone: encode every prompt, then free it
    tok = AutoTokenizer.from_pretrained(root / "tokenizer")
    te_cfg = AutoConfig.from_pretrained(root / "text_encoder")
    te = build(lambda: Qwen3ForCausalLM(te_cfg), root / "text_encoder", dev, dt)
    te.lm_head = torch.nn.Identity()  # only hidden states are used
    embeds = {}
    with torch.no_grad():
        for name in a.scenes:
            embeds[name] = Flux2KleinPipeline._get_qwen3_prompt_embeds(
                text_encoder=te, tokenizer=tok, prompt=[prompt_for(a, name)], device=dev).to("cpu")
    del te
    gc.collect()
    torch.cuda.empty_cache()

    # 2) transformer + VAE on the GPU, LoRA on top
    tr = build(lambda: Flux2Transformer2DModel.from_config(Flux2Transformer2DModel.load_config(root / "transformer")),
               root / "transformer", dev, dt)
    vae = build(lambda: AutoencoderKLFlux2.from_config(AutoencoderKLFlux2.load_config(root / "vae")),
                root / "vae", dev, dt)
    sch = FlowMatchEulerDiscreteScheduler.from_pretrained(root / "scheduler")
    pipe = Flux2KleinPipeline(scheduler=sch, vae=vae, text_encoder=None, tokenizer=None, transformer=tr)
    pipe.load_lora_weights(a.lora, adapter_name="me")
    pipe.set_adapters(["me"], adapter_weights=[a.scale])
    for name in a.scenes:
        for seed in range(a.seed0, a.seed0 + a.seeds):
            g = torch.Generator("cuda").manual_seed(seed)
            img = pipe(prompt_embeds=embeds[name].to(dev), num_inference_steps=4, guidance_scale=1.0,
                       width=a.width, height=a.height, generator=g).images[0]
            p = out / f"{name}_s{seed}.png"
            img.save(p)
            print(p, flush=True)


def run_offload(a, out):
    pipe = Flux2KleinPipeline.from_pretrained(REPO, torch_dtype=torch.bfloat16)
    pipe.load_lora_weights(a.lora, adapter_name="me")
    pipe.set_adapters(["me"], adapter_weights=[a.scale])
    pipe.enable_model_cpu_offload()  # text encoder and transformer take turns on the GPU
    for name in a.scenes:
        for seed in range(a.seed0, a.seed0 + a.seeds):
            g = torch.Generator("cuda").manual_seed(seed)
            img = pipe(prompt=prompt_for(a, name), num_inference_steps=4, guidance_scale=1.0,
                       width=a.width, height=a.height, generator=g).images[0]
            p = out / f"{name}_s{seed}.png"
            img.save(p)
            print(p, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lora", required=True)
    ap.add_argument("--trigger", default="rgnrr")
    ap.add_argument("--scale", type=float, default=1.0, help="LoRA strength")
    ap.add_argument("--extra", default="", help="words added after the scene (pose, angle, expression)")
    ap.add_argument("--look", default="bald head, ginger beard", help="appearance words after the trigger")
    ap.add_argument("--scenes", nargs="*", default=list(SCENES))
    ap.add_argument("--seeds", type=int, default=4)
    ap.add_argument("--seed0", type=int, default=1000, help="first seed")
    ap.add_argument("--width", type=int, default=1088)
    ap.add_argument("--height", type=int, default=1360)
    ap.add_argument("--out", default="renders")
    ap.add_argument("--offload", action="store_true", help="stock diffusers load + cpu offload (needs RAM)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (run_offload if a.offload else run_lowmem)(a, out)


if __name__ == "__main__":
    main()
