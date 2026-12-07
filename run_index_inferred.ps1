$env:NO_PROXY = "127.0.0.1,localhost"
$env:PYTHONIOENCODING = "utf-8"
$env:MNEMOSTACK_PROVIDER = "ollama"
$env:MNEMOSTACK_LLM_PROVIDER = "ollama"
$env:MNEMOSTACK_EMBEDDING_MODEL = "nomic-embed-text"
$env:MNEMOSTACK_LLM_MODEL = "llama3.2:3b"
$env:MNEMOSTACK_QDRANT_URL = "http://127.0.0.1:6333"
$env:MNEMOSTACK_GRAPH_URI = "bolt://127.0.0.1:7687"
$env:MNEMOSTACK_GRAPH_USER = "neo4j"
$env:MNEMOSTACK_GRAPH_PASSWORD = "11111111"
$env:MNEMOSTACK_GRAPH_DATABASE = "llm-kg-1"

D:\SDKs\Python310\python.exe index_inferred.py D:\Projects\Perimeter\Perimeter\results `
  --collection perimeter `
  --tenant llm-kg-1 `
  --qdrant http://127.0.0.1:6333 `
  --ollama-host http://127.0.0.1:11434 `
  --embedding-model nomic-embed-text `
  --batch-size 32