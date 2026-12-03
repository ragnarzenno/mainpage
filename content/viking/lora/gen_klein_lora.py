#!/usr/bin/env python3
"""Generate Viking portraits with FLUX.2 klein 4B (distilled, 4 steps) + personal LoRA on a local NVIDIA GPU.

  python gen_klein_lora.py --lora output/rgnrr_klein4b_v1/rgnrr_klein4b_v1.safetensors --out renders --seeds 4
Then 4K: python ../pipeline.py finish renders/*.png --out final4k   (SR x4 + GPEN-1024 + skin + grain)
"""
import argparse
import json
from pathlib import Path

import torch
from diffusers import Flux2KleinPipeline

STYLE = ("Editorial magazine portrait photograph, shot on Hasselblad X2D, 90mm f/2, professional cinematic "
         "lighting, natural skin texture with visible pores, tack-sharp eyes, photorealistic, subtle film grain.")
SCENES = json.loads((Path(__file__).resolve().parent.parent / "scenes.json").read_text(encoding="utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lora", required=True)
    ap.add_argument("--trigger", default="rgnrr")
    ap.add_argument("--scale", type=float, default=1.0, help="LoRA strength")
    ap.add_argument("--scenes", nargs="*", default=list(SCENES))
    ap.add_argument("--seeds", type=int, default=4)
    ap.add_argument("--width", type=int, default=1088)
    ap.add_argument("--height", type=int, default=1360)
    ap.add_argument("--out", default="renders")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    pipe = Flux2KleinPipeline.from_pretrained("black-forest-labs/FLUX.2-klein-4B", torch_dtype=torch.bfloat16)
    pipe.load_lora_weights(a.lora, adapter_name="me")
    pipe.set_adapters(["me"], adapter_weights=[a.scale])
    pipe.enable_model_cpu_offload()  # 16 GB: text encoder and transformer take turns on the GPU
    for name in a.scenes:
        prompt = f"photo of {a.trigger} man, bald head, ginger beard. {SCENES[name]['prompt']} {STYLE}"
        for seed in range(a.seeds):
            g = torch.Generator("cuda").manual_seed(1000 + seed)
            img = pipe(prompt=prompt, num_inference_steps=4, guidance_scale=1.0,
                       width=a.width, height=a.height, generator=g).images[0]
            p = out / f"{name}_s{seed}.png"
            img.save(p)
            print(p, flush=True)


if __name__ == "__main__":
    main()
