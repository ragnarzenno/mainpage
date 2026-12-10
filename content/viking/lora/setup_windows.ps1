# ai-toolkit (ostris) for FLUX.2 klein 4B LoRA on RTX 50xx (Blackwell needs CUDA 12.8+ torch builds).
# Run in PowerShell from the folder where the toolkit should live, e.g. D:\ai
$ErrorActionPreference = "Stop"
winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
winget install -e --id Git.Git --accept-source-agreements --accept-package-agreements
git clone https://github.com/ostris/ai-toolkit.git
Set-Location ai-toolkit
git submodule update --init --recursive
py -3.12 -m venv venv
.\venv\Scripts\python -m pip install --upgrade pip
.\venv\Scripts\pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128
.\venv\Scripts\pip install -r requirements.txt
.\venv\Scripts\python -c "import torch;print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
