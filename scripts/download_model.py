from huggingface_hub import snapshot_download
from retriever.core import MODEL, ROOT
# Shared HF cache: download only PyTorch safetensors and tokenizer/config files.
path=snapshot_download(MODEL,cache_dir=str(ROOT/'storage/models'),allow_patterns=['*.json','*.txt','*.model','*.safetensors','1_Pooling/*'],ignore_patterns=['onnx/*','openvino/*'])
print(path)
