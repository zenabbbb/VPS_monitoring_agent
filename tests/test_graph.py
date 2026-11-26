import pytest

from vpsmon.graph import render, store


def build():
    store.upsert_node(id="host:vps-1", type="host", kind="vps", name="vps-1", details={"os": "Debian 12"})
    store.upsert_node(id="svc:api", type="service", kind="backend", name="api", summary="Orders API")
    store.upsert_node(id="svc:db", type="service", kind="database", name="db")
    store.upsert_node(id="proc:api-1", type="process", kind="container", name="api-1", details={"ports": [8000]})
    store.upsert_edge("proc:api-1", "host:vps-1", "runs_on")
    store.upsert_edge("proc:api-1", "svc:api", "part_of")
    store.upsert_edge("svc:api", "svc:db", "talks_to", {"how": "database", "port": 5432, "waits_for_answer": True})
    store.upsert_node(id="api:route:GET /orders", type="entry_point", kind="backend_route", name="GET /orders",
                      service="api", source_file="api/routes.py", source_line=10)
    store.upsert_node(id="api:comp:OrderRepo", type="component", kind="repository", name="OrderRepo", service="api")
    store.upsert_node(id="api:table:orders", type="resource", kind="table", name="orders", service="api")
    store.upsert_node(id="api:log:app", type="resource", kind="log_source", name="app log", service="api",
                      details={"command": "docker logs api-1", "default": False})
    store.upsert_edge("svc:api", "api:route:GET /orders", "exposes")
    store.upsert_edge("api:route:GET /orders", "api:comp:OrderRepo", "passes_through")
    store.upsert_edge("api:comp:OrderRepo", "api:table:orders", "uses", {"action": "read"})
    store.upsert_edge("svc:api", "api:log:app", "writes_to")


def test_build_and_render():
    build()
    md = render.system_markdown()
    assert "api-1" in md and "talks to **db**" in md
    smd = render.service_markdown("api")
    assert "GET /orders" in smd and "orders (read)" in smd and "[api/routes.py:10]" in smd
    assert store.nodes_for_files(["api/routes.py"])[0]["id"] == "api:route:GET /orders"


def test_rules():
    build()
    with pytest.raises(store.GraphError):
        store.upsert_node(id="x", type="entry_point", kind="backend_route", name="x")  # no service
    with pytest.raises(store.GraphError):
        store.upsert_node(id="x", type="entry_point", kind="table", name="x", service="api")  # wrong type for kind
    with pytest.raises(store.GraphError):
        store.upsert_edge("api:comp:OrderRepo", "api:table:orders", "uses")  # no action
    with pytest.raises(store.GraphError):
        store.upsert_edge("svc:api", "host:vps-1", "runs_on")
    n = store.upsert_node(id="api:x", type="component", kind="Event Bus", name="bus", service="api")
    assert n["kind"] == "event_bus"


def test_delete_cascades():
    build()
    store.delete_node("api:table:orders")
    out, _ = store.edges_of("api:comp:OrderRepo")
    assert out == []
