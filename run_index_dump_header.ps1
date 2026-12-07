$env:NO_PROXY = "127.0.0.1,localhost"
$env:PYTHONIOENCODING = "utf-8"
$env:MNEMOSTACK_GRAPH_URI = "bolt://127.0.0.1:7687"
$env:MNEMOSTACK_GRAPH_USER = "neo4j"
$env:MNEMOSTACK_GRAPH_PASSWORD = "11111111"
$env:MNEMOSTACK_GRAPH_DATABASE = "llm-kg-1"

python index_astdump.py dump_header.json --memgraph-uri bolt://127.0.0.1:7687 --tenant llm-kg-1