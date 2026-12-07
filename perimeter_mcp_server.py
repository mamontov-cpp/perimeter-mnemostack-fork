import atexit

from mnemostack.config import Config
from mnemostack.mcp.server import build_server
from perimeter_graph import PerimeterGraph, PerimeterGraphRetriever, register_perimeter_graph_tools


def main() -> int:
    cfg = Config.load()
    if not cfg.graph.uri:
        raise RuntimeError("Set MNEMOSTACK_GRAPH_URI before starting the Perimeter MCP server")

    tenant = cfg.recall.tenant or "llm-kg-1"
    graph = PerimeterGraph(
        cfg.graph.uri,
        tenant=tenant,
        user=cfg.graph.user or "",
        password=cfg.graph.password or "",
        database=cfg.graph.database or "llm-kg-1",
        timeout=cfg.graph.timeout,
    )
    atexit.register(graph.close)
    retriever = PerimeterGraphRetriever(graph, tenant=tenant)

    mcp = build_server(
        collection=cfg.vector.collection,
        embedding_provider=cfg.embedding.provider,
        embedding_model=cfg.embedding.model,
        ollama_host=cfg.embedding.ollama_host,
        embedding_timeout=cfg.embedding.timeout,
        llm_provider=cfg.llm.provider,
        llm_model=cfg.llm.model,
        llm_host=cfg.llm.host,
        llm_timeout=cfg.llm.timeout,
        qdrant_host=cfg.vector.host,
        memgraph_uri=cfg.graph.uri,
        graph_timeout=cfg.graph.timeout,
        graph_user=cfg.graph.user or "",
        graph_password=cfg.graph.password or "",
        graph_database=cfg.graph.database or "llm-kg-1",
        bm25_paths=cfg.recall.bm25_paths,
        rerank_mode=cfg.recall.rerank_mode,
        token_budget=cfg.recall.token_budget,
        text_search=cfg.recall.text_search,
        text_key=cfg.recall.text_key,
        timestamp_key=cfg.recall.timestamp_key,
        timestamp_format=cfg.recall.timestamp_format,
        default_tenant=tenant,
        overall_deadline=cfg.recall.overall_deadline,
        secret_policy=cfg.ingest.secret_policy,
        remote_window_size=cfg.ingest.remote_window_size,
    )
    register_perimeter_graph_tools(mcp, retriever)
    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
