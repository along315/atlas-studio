"""独立验收 P07。通过创作、恢复和重写后的持久记录核对工作流。"""

import json

from fastapi.testclient import TestClient


def test_resume_keeps_completed_outputs_and_stream_cursor(
    client: TestClient, other_client: TestClient, reviewer_client: TestClient
) -> None:
    """验证失败重试和事件续传。参数为甲乙店管理员和甲店审核员客户端。无返回值，断言失败抛 AssertionError。"""
    request = {
        "brief": "为远行服务包写一份双指南使用说明", "product_id": "TRAVEL-01", "tone": "实用",
        "request_id": "qa-partial-article", "image_count": 2, "simulate_failure": True,
    }
    url = "/api/articles?wait=true"
    assert reviewer_client.post(url, json=request).status_code == 403
    failed = client.post(url, json=request).raise_for_status().json()
    assert failed["status"] == "failed" and failed["error"] and len(failed["images"]) == 1
    path = "/api/articles/" + failed["id"]
    assert other_client.get(path).status_code == 404
    first = failed["images"][0]
    assert other_client.get(first["url"]).status_code == 404
    before = client.get(path + "/history").json()["events"]
    assert before[-1]["type"] == "failed"
    resumed = client.post(path + "/resume?wait=true", json={"version": failed["version"]}).raise_for_status().json()
    assert resumed["status"] == "completed" and resumed["version"] == failed["version"]
    assert resumed["body"] == failed["body"] and len(resumed["images"]) == 2
    assert first["id"] in {image["id"] for image in resumed["images"]}
    # 不能仅比较正文。离线写作可重复产生一样的文字，重复调用会在指标中留下痕迹。
    for node in ("topic", "writing"):
        prior = [item for item in failed["metrics"] if item["node"] == node]
        assert prior and prior == [item for item in resumed["metrics"] if item["node"] == node]
    assert client.post(url, json=request).json()["id"] == failed["id"]
    assert client.get("/api/articles").json()["total"] == 1
    stream = client.get(path + "/events", headers={"Last-Event-ID": str(before[-1]["seq"])}).raise_for_status()
    suffix = [json.loads(line[5:]) for line in stream.text.splitlines() if line.startswith("data:")]
    full = client.get(path + "/history").json()["events"]
    assert [item["seq"] for item in suffix] == [item["seq"] for item in full[len(before):]]
    assert suffix[-1]["type"] == "done" and suffix[-1]["article"]["body"] == resumed["body"]


def test_rewrite_preserves_version_and_rejects_stale_selection(client: TestClient) -> None:
    """验证历史正文保留且旧图不能误选。参数为管理员客户端。无返回值，断言失败抛 AssertionError。"""
    original = client.post("/api/articles?wait=true", json={
        "brief": "远行服务包的打包步骤", "tone": "专业", "product_id": "TRAVEL-01",
        "image_count": 1, "request_id": "qa-rewrite-article",
    }).raise_for_status().json()
    path = "/api/articles/" + original["id"]
    updated = client.post(path + "/rewrite?wait=true", json={
        "instruction": "增加一段面向初次出行者的提醒", "version": original["version"],
    }).raise_for_status().json()
    assert updated["topic"] == original["topic"] and updated["version"] == original["version"] + 1
    versions = client.get(path + "/history").json()["versions"]
    assert {row["version"]: row["body"] for row in versions} == {
        original["version"]: original["body"], updated["version"]: updated["body"],
    }
    assert client.post(path + "/adopt", json={
        "version": original["version"], "image_ids": [original["images"][0]["id"]],
    }).status_code == 409
    assert all(item["asset_id"] is None for item in client.get(path).json()["images"])
