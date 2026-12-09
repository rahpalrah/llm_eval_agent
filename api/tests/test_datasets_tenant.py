from tests.conftest import make_dataset, make_evaluator

ITEMS = [
    {
        "external_id": f"q{i}",
        "input": f"{i}+{i}",
        "reference": str(2 * i),
        "metadata": {"cluster": f"c{i % 2}"},
    }
    for i in range(1, 5)
]


def test_dataset_versioning_and_freeze(proj):
    ds, v = make_dataset(proj, ITEMS, freeze=False)
    assert v == 1
    # another add extends the same draft (upsert by external_id)
    r = proj.post(
        f"/v1/datasets/{ds['id']}/items",
        {"items": [{"external_id": "q5", "input": "5+5", "reference": "10"}]},
    )
    assert r.json()["version"] == 1 and r.json()["item_count"] == 5
    assert proj.post(f"/v1/datasets/{ds['id']}/versions/1/freeze").json()["frozen"] is True
    # frozen is immutable when addressed explicitly
    r = proj.post(
        f"/v1/datasets/{ds['id']}/items?version=1", {"items": [{"external_id": "z", "input": "z"}]}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "dataset_frozen"
    # without version a new draft v2 carries v1 forward
    r = proj.post(
        f"/v1/datasets/{ds['id']}/items",
        {"items": [{"external_id": "q6", "input": "6+6", "reference": "12"}]},
    )
    assert r.json()["version"] == 2 and r.json()["item_count"] == 6
    v1_items = proj.get(f"/v1/datasets/{ds['id']}/items?version=1&limit=100").json()["data"]
    assert len(v1_items) == 5
    detail = proj.get(f"/v1/datasets/{ds['id']}").json()
    assert [(x["version"], x["frozen"], x["item_count"]) for x in detail["versions"]] == [
        (2, False, 6),
        (1, True, 5),
    ]
    assert detail["latest_frozen_version"] == 1


def test_items_pagination_and_empty_freeze(proj):
    ds, _ = make_dataset(
        proj, [{"external_id": f"i{i}", "input": i} for i in range(5)], freeze=False
    )
    p1 = proj.get(f"/v1/datasets/{ds['id']}/items?limit=2").json()
    assert len(p1["data"]) == 2 and p1["next_cursor"]
    seen = {x["external_id"] for x in p1["data"]}
    p2 = proj.get(f"/v1/datasets/{ds['id']}/items?limit=10&cursor={p1['next_cursor']}").json()
    assert (
        p2["next_cursor"] is None
        and len(p2["data"]) == 3
        and not seen & {x["external_id"] for x in p2["data"]}
    )
    assert proj.get(f"/v1/datasets/{ds['id']}/items?cursor=garbage").status_code == 400


def test_items_from_traces(proj):
    proj.post("/v1/traces", {"traces": [{"trace_id": "tr-1", "input": "hello", "output": "hi"}]})
    ds = proj.post("/v1/datasets", {"name": "from-traces"}).json()
    r = proj.post(
        f"/v1/datasets/{ds['id']}/items/from-traces",
        {"trace_ids": ["tr-1"], "reference_from_output": True},
    )
    assert r.status_code == 201 and r.json()["added"] == 1
    item = proj.get(f"/v1/datasets/{ds['id']}/items").json()["data"][0]
    assert item["input"] == "hello" and item["reference"] == "hi" and item["source_trace_id"]


def test_tenant_isolation(proj, other):
    ds, v = make_dataset(proj, ITEMS)
    ev = make_evaluator(proj, "em", "l1.exact_match", {})
    run = proj.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [ev["id"]],
            "observations": [{"item_id": "q1", "observation": {"output": "2"}}],
        },
    ).json()
    proj.post("/v1/traces", {"traces": [{"trace_id": "mine", "input": "x"}]})
    for path in (
        f"/v1/datasets/{ds['id']}",
        f"/v1/datasets/{ds['id']}/items",
        f"/v1/evaluators/{ev['id']}",
        f"/v1/runs/{run['id']}",
        f"/v1/runs/{run['id']}/results",
        "/v1/traces/mine",
    ):
        assert other.get(path).status_code == 404, path
    assert (
        other.post(
            f"/v1/datasets/{ds['id']}/items", {"items": [{"external_id": "x", "input": 1}]}
        ).status_code
        == 404
    )
    assert other.post(f"/v1/runs/{run['id']}/cancel").status_code == 404
    # B cannot use A's ids as references
    ds2, _ = make_dataset(other, ITEMS)
    r = other.post("/v1/runs", {"dataset_id": ds2["id"], "evaluator_ids": [ev["id"]]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_evaluator"
    assert other.get("/v1/datasets").json()["data"][0]["id"] == ds2["id"]
    assert other.get("/v1/traces").json()["data"] == []
    assert other.get("/v1/evaluators").json()["data"] == []


def test_dataset_name_conflict(proj):
    assert proj.post("/v1/datasets", {"name": "dup"}).status_code == 201
    assert proj.post("/v1/datasets", {"name": "dup"}).status_code == 409
