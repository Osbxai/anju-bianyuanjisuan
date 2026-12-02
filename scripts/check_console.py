"""Headless console interaction against disposable source state; no operator browser profile."""

import base64
import json
import secrets
import sys
import tempfile
import threading
import time
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright

from device_agent.auth import protect
from device_agent.device_service import DeviceService
from gateway import combined_handler
from mqtt_dashboard import Monitor


def main():
    with tempfile.TemporaryDirectory() as temp:
        service = DeviceService(Path(temp) / "db")
        spec = json.loads(Path("examples/care-lamp.device-spec.json").read_text(encoding="utf-8"))
        service.create_product({"id": "fixture", "deviceSpec": spec})
        for did in ("room-a", "room-b"):
            service.register("fixture", {"id": did})
        client = Mock()
        client.is_connected.return_value = False
        monitor = Monitor(client)
        handler = protect(combined_handler(service, monitor), service)

        def fake_model(messages, tools):
            if messages[-1]["role"] == "tool":
                return {"content": "Explicit visual fixture analyzed"}
            if any(tool["function"]["name"] == "inspect_visual_context" for tool in tools):
                return {
                    "tool_calls": [
                        {
                            "id": "look",
                            "function": {"name": "inspect_visual_context", "arguments": "{}"},
                        }
                    ]
                }
            if not tools:
                return {"content": json.dumps(spec)}
            return {"content": "Virtual console fixture response"}

        handler.agent._model = fake_model
        visual_calls = []

        def visual_fixture(messages, tools):
            assert tools == []
            visual_calls.append(messages)
            return {"content": "Synthetic pixel fixture; no real scene or diagnosis"}

        handler.agent.visual_context.model = visual_fixture
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        base = "http://127.0.0.1:" + str(server.server_port)
        try:
            with sync_playwright() as runner:
                browser = runner.chromium.launch(
                    executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                    headless=True,
                )
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                response = context.request.post(
                    base + "/api/auth/setup",
                    form={"username": "console-fixture", "password": secrets.token_urlsafe(24)},
                )
                assert response.ok
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base + "/workspace/create")
                page.wait_for_function("document.querySelector('#device').options.length === 2")
                page.select_option("#device", "room-b")
                page.reload()
                page.wait_for_function("document.querySelector('#device').value === 'room-b'")
                page.evaluate("window.scrollTo(0,0)")
                self_options = page.locator("#sdk-language option").evaluate_all(
                    "options=>options.map(item=>item.value)"
                )
                assert set(self_options) == {"python", "nodejs", "bun", "c"}
                for language, entry in [("bun", "device.mjs"), ("c", "device.c")]:
                    page.select_option("#sdk-language", language)
                    with page.expect_download() as downloaded:
                        page.click("#device-sdk-download")
                    with zipfile.ZipFile(downloaded.value.path()) as sdk:
                        assert entry in sdk.namelist()
                page.locator("#prompt-task").locator("..").locator("..").evaluate(
                    "details => details.open = true"
                )
                page.fill("#product-description", "virtual fixture draft")
                page.select_option("#prompt-task", "device.modeling")
                page.click("#prompt-task-run")
                page.wait_for_function(
                    "document.querySelector('#prompt-task-result').textContent.includes('commands')"
                )
                assert (
                    json.loads(page.locator("#product-spec").input_value())["name"] == spec["name"]
                )
                invalid_spec = json.loads(json.dumps(spec))
                invalid_spec["commands"]["set_light"]["parameters"]["on"]["type"] = "invalid"
                page.fill("#product-spec", json.dumps(invalid_spec, indent=2))
                page.click("#product-validate")
                page.wait_for_function(
                    "document.querySelector('#product-spec').getAttribute('aria-invalid') === 'true'"
                )
                assert "行" in page.locator("#product-result").text_content()
                selection = page.locator("#product-spec").evaluate(
                    "node => node.value.slice(node.selectionStart,node.selectionEnd)"
                )
                assert selection == '"type"'
                page.click("#product-load")
                page.evaluate("window.scrollTo(0,0)")
                page.screenshot(path="evidence/console-create.png", full_page=True)
                page.goto(base + "/workspace/settings")
                page.wait_for_function(
                    "document.querySelector('#settings-status').textContent.length > 0"
                )
                page.locator("#credits-limit").locator("..").locator("..").evaluate(
                    "details => details.open = true"
                )
                page.fill("#credits-limit", "123456")
                page.fill("#credits-input-rate", "2.5")
                page.fill("#credits-output-rate", "7.5")
                page.fill("#model-name", "fixture-model")
                page.fill("#model-key", "temporary-console-secret")
                page.click("#settings-save")
                page.wait_for_function(
                    "document.querySelector('#notice').textContent.includes('保存')"
                )
                page.reload()
                page.wait_for_function(
                    "document.querySelector('#model-name').value === 'fixture-model'"
                )
                assert page.input_value("#model-key") == ""
                assert "temporary-console-secret" not in page.content()
                page.select_option('select[aria-label="显示主题"]', "dark")
                page.reload()
                page.wait_for_function("document.documentElement.dataset.theme === 'dark'")
                page.get_by_text("工作区与人工审批", exact=True).click()
                page.check("#allow-write-file")
                with page.expect_response(
                    lambda response: (
                        "/api/agent-config" in response.url and response.request.method == "PATCH"
                    )
                ) as saved:
                    page.click("#settings-save")
                assert saved.value.ok
                first = handler.agent.capabilities.execute(
                    "write_file",
                    {"path": "fixture.txt", "content": "temporary approved fixture"},
                    "fixture",
                    "room-b",
                    "deny-write",
                    None,
                )
                page.click("#approvals-reload")
                page.wait_for_function(
                    "document.querySelector('#pending-approvals').textContent.includes('fixture.txt')"
                )
                assert handler.agent.configuration()["aiCredits"]["monthlyTokenLimit"] == 123456
                assert handler.agent.configuration()["aiCredits"]["inputRatePerMillion"] == 2.5
                page.locator("#pending-approvals").get_by_text("拒绝", exact=True).click()
                page.wait_for_function(
                    "document.querySelector('#pending-approvals').textContent.includes('暂无')"
                )
                assert (
                    handler.agent.capabilities.workspace.get(first["approvalId"])["status"]
                    == "denied"
                )
                assert not (Path(temp) / "workspace/fixture.txt").exists()
                second = handler.agent.capabilities.execute(
                    "write_file",
                    {"path": "fixture.txt", "content": "temporary approved fixture"},
                    "fixture",
                    "room-b",
                    "allow-write",
                    None,
                )
                page.click("#approvals-reload")
                page.wait_for_function(
                    "document.querySelector('#pending-approvals').textContent.includes('fixture.txt')"
                )
                page.locator("#pending-approvals").get_by_text("批准并执行", exact=True).click()
                page.wait_for_function(
                    "document.querySelector('#pending-approvals').textContent.includes('暂无')"
                )
                assert (
                    handler.agent.capabilities.workspace.get(second["approvalId"])["status"]
                    == "completed"
                )
                assert (Path(temp) / "workspace/fixture.txt").read_text(
                    encoding="utf-8"
                ) == "temporary approved fixture"
                previous_executor = handler.agent.execute
                handler.agent.execute = lambda command: {
                    "requestId": command["requestId"],
                    "code": 0,
                    "state": command["input"],
                    "virtual": True,
                }
                try:
                    job = handler.agent.capabilities.jobs.request(
                        "fixture", "room-b", {"jobId": "signal_test"}, "browser-job"
                    )
                    page.click("#approvals-reload")
                    page.wait_for_function(
                        "document.querySelector('#pending-approvals').textContent.includes('signal_test')"
                    )
                    page.locator("#pending-approvals").get_by_text("批准并执行", exact=True).click()
                    page.wait_for_function(
                        "document.querySelector('#pending-approvals').textContent.includes('暂无')"
                    )
                    assert (
                        handler.agent.capabilities.jobs.get(job["approvalId"])["status"]
                        == "completed"
                    )
                finally:
                    handler.agent.execute = previous_executor
                page.evaluate("window.scrollTo(0,0)")
                page.screenshot(path="evidence/console-settings.png", full_page=True)
                page.goto(base + "/workspace/workflows")
                page.click("#workflow-new")
                page.locator('#flow-canvas rect[aria-label="step-0 log_event"]').click()
                page.wait_for_function("document.querySelector('#flow-node-dialog').open")
                node = json.loads(page.locator("#flow-node-config").input_value())
                node["message"] = "Edited virtual fixture node"
                page.fill("#flow-field-message", node["message"])
                page.click("#flow-node-apply")
                assert "Edited virtual fixture node" in page.locator("#definition").input_value()
                page.click("#save")
                page.wait_for_function(
                    "document.querySelector('#notice').textContent.includes('已保存')"
                )
                assert page.locator("#flow-canvas").locator("text").count() > 0
                page.evaluate("window.scrollTo(0,0)")
                page.screenshot(path="evidence/console-workflows.png", full_page=True)
                page.goto(base + "/workspace/schedules")
                page.wait_for_function("document.querySelector('#device').value === 'room-b'")
                page.fill("#instruction", "Inspect the virtual fixture")
                page.select_option("#schedule-kind", "interval")
                page.fill("#schedule-expression", "60s")
                page.fill("#schedule-zone", "Asia/Shanghai")
                page.click("#schedule")
                page.wait_for_function(
                    "document.querySelector('#timers').textContent.includes('Asia/Shanghai')"
                )
                page.evaluate("window.scrollTo(0,0)")
                page.screenshot(path="evidence/console-schedules.png", full_page=True)
                page.goto(base + "/manage")
                page.get_by_text("附加图片进行视觉分析", exact=True).click()
                image = base64.b64decode(
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6r9sAAAAASUVORK5CYII="
                )
                page.locator("#vision-image").set_input_files(
                    {"name": "synthetic-pixel.png", "mimeType": "image/png", "buffer": image}
                )
                page.click("#vision-upload")
                page.wait_for_function(
                    "document.querySelector('#vision-state').textContent.includes('已暂存1张')"
                )
                page.fill("#message", "Analyze only the uploaded synthetic fixture")
                page.click("#chat")
                page.wait_for_function(
                    "document.querySelector('#answer').textContent.includes('Explicit visual fixture analyzed')"
                )
                assert len(visual_calls) == 1
                page.wait_for_function(
                    "document.querySelector('#vision-state').textContent.includes('图片已清除')"
                )
                assert context.request.get(base + "/api/vision/frames").json()["frames"] == []
                page.goto(base + "/")
                page.evaluate(
                    "window.longTasks=[];new PerformanceObserver(list=>window.longTasks.push(...list.getEntries().map(item=>item.duration))).observe({type:'longtask',buffered:false})"
                )

                def produce():
                    for index in range(150):
                        monitor.receive(
                            "care/events",
                            json.dumps(
                                {
                                    "event_id": str(index),
                                    "transition": "opened",
                                    "input_source": "synthetic console load",
                                }
                            ),
                        )
                        time.sleep(0.02)

                producer = threading.Thread(target=produce)
                producer.start()
                page.wait_for_timeout(4000)
                producer.join()
                assert page.locator("#event-rows tr").count() <= 30
                longest = page.evaluate("Math.max(0,...window.longTasks)")
                assert longest < 200, ("Long browser task", longest)
                assert not errors, errors
                browser.close()
                print(
                    json.dumps(
                        {
                            "consoleInteractions": "passed",
                            "deviceSelectionPersistent": True,
                            "themePersistent": True,
                            "secretsRedacted": True,
                            "usageRatesAndQuotaSaved": True,
                            "workspaceApprovalAndDenial": True,
                            "deviceJobApprovalExecuted": True,
                            "promptTaskDraftVerified": True,
                            "sdkRuntimeOptions": 4,
                            "sdkDownloadsVerified": ["bun", "c"],
                            "workflowSaved": True,
                            "workflowNodeDialogEdited": True,
                            "workflowNodeFieldsEdited": True,
                            "productErrorLineColumnSelected": True,
                            "visualUploadToolAnalysisAndCleanup": True,
                            "visualModelIsExplicitFixture": True,
                            "timerTimezoneDisplayed": True,
                            "syntheticEventsPerSecond": 50,
                            "longestBrowserTaskMs": round(longest, 2),
                            "pageErrors": errors,
                            "disposableState": True,
                        }
                    )
                )
        finally:
            handler.streams.shutdown()
            server.shutdown()
            thread.join()
            server.server_close()
            service.db.close()


if __name__ == "__main__":
    main()
