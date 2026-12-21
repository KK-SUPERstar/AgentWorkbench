import json
import pathlib

import httpx

env = json.loads(pathlib.Path(r"G:\aw-merge\qa\.run\web\env.json").read_text(encoding="utf-8"))
client = httpx.Client(base_url=env["base_url"], headers={"Authorization": f"Bearer {env['token']}"}, timeout=30)
sessions = client.get("/sessions", params={"limit": 80}).json()["items"]
target = [s for s in sessions if s["name"].startswith("QA S2 alpha")][0]
docs = client.get(f"/sessions/{target['id']}/canvas/documents").json()["items"]
print("docs", [(d["id"], d.get("revision"), d.get("title")) for d in docs])
doc = docs[0]
for revision in (-1, 0, 999):
    response = client.patch(
        f"/sessions/{target['id']}/canvas/documents/{doc['id']}",
        json={
            "request_id": f"probe-{revision}",
            "expected_revision": revision,
            "ops": [{"op": "set_title", "title": f"probe-{revision}"}],
        },
    )
    print(revision, response.status_code, response.text[:200])
print("after", client.get(f"/sessions/{target['id']}/canvas/documents/{doc['id']}").json().get("title"))
