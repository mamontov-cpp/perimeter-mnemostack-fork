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

mnemostack index-markdown D:\Projects\Perimeter\Perimeter\docs --collection local-memory