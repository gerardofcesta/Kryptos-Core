# Example Modelfiles

A `Modelfile` tells Ollama which model to start from, with which settings and instructions. The two examples here create `local-general` and `local-worker`; change the model and the context length to suit your graphics card.

```powershell
ollama create local-worker -f .\models\modelfiles\local-worker.Modelfile
```

If the base model is not installed yet, Ollama downloads it.

A new file needs only this:

```dockerfile
FROM <model>:<tag>
PARAMETER num_ctx 16384
PARAMETER temperature 0.2
SYSTEM """
You are a precise and concise technical assistant. Answer in the user's language.
"""
```

Name it `<name>.Modelfile`. Kryptos Core lists the files of this folder with the installed models (`GET /api/models/inventory`).
