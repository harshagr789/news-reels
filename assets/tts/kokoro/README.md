# Kokoro voice model

The narrator voice (`voice.provider: kokoro`) runs locally with the open-source Kokoro model
(Apache-2.0). The model files are not in git. Download them into this folder:

```powershell
.\.venv\Scripts\python.exe -m pip install kokoro-onnx soundfile
Invoke-WebRequest https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx -OutFile assets\tts\kokoro\kokoro-v1.0.onnx
Invoke-WebRequest https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin -OutFile assets\tts\kokoro\voices-v1.0.bin
```
