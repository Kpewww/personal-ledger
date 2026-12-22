"""Local, synthetic HTTP service for the finance-report frontend."""
import argparse
import hashlib
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

EXAMPLES = Path(__file__).resolve().parents[1] / "contracts" / "examples"
PREFIX = "/api/v1"


def example(name):
    return json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))


def frozen_report():
    return {
        "header": example("reports")["reports"][0],
        "dashboard": example("dashboard"),
        "subscriptions": example("subscriptions"),
        **example("report-notes"),
    }


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


class DemoService:
    def __init__(self):
        self.version = example("dashboard")["version"]
        self.jobs = {}
        self.answers = {}
        self.saved = {}
        self.requests = {}
        fx = example("friends")
        self.me = dict(fx["me"]["owner"])
        self.member = dict(fx["me"]["member"])
        self.access = [dict(r) for r in fx["requests"]["requests"]]
        self.sequence = 0
        self.connections = {"demo-a": "plaid", "demo-b": "snapshot"}
        self.used_public_tokens = set()
        self.login_token_used = False
        self.evidence_token = False
        self.widget_token = False
        sample = example("report-job")
        self.report_job = dict(sample["plan"])
        self.frozen_reports = {}
        self.quick_jobs = {}

    def next_id(self, prefix):
        self.sequence += 1
        return f"demo-{prefix}-{self.sequence}"

    def require_version(self, version):
        if not version:
            raise ApiError(400, "BAD_REQUEST", "需要指定数据版本。")
        if version != self.version:
            raise ApiError(409, "VERSION_EXPIRED", "请重新读取看板和订阅。")

    def get(self, path, query, scenario=None):
        version = query.get("version", [None])[0]
        fx = example("friends")
        if path == "/me":
            return 200, self.member if scenario == "member" else self.me
        if path == "/me/export":
            return 200, {"exportedAt": "2026-03-07T18:00:00Z", "user": self.me, "dashboard": example("dashboard")}
        if path == "/admin/invites":
            return 200, fx["invites"]
        if path == "/admin/users":
            return 200, fx["users"]
        if path == "/admin/requests":
            return 200, {"requests": self.access}
        if path == "/dashboard":
            if version is not None:
                self.require_version(version)
            return 200, example("dashboard")
        if path == "/evidence/token":
            return 200, example("evidence-token")["status" if self.evidence_token else "statusEmpty"]
        if path == "/widget/token":
            return 200, example("widget-token")["status" if self.widget_token else "statusEmpty"]
        if path == "/subscriptions":
            self.require_version(version)
            return 200, example("subscriptions")
        if path == "/reports":
            index = example("reports")
            index["reports"] += [r["header"] for r in self.frozen_reports.values()]
            return 200, index
        if path == "/reports/" + example("reports")["reports"][0]["id"]:
            return 200, frozen_report()
        if path.removeprefix("/reports/") in self.frozen_reports:
            return 200, self.frozen_reports[path.removeprefix("/reports/")]
        if path == "/report-jobs":
            return 200, {"jobs": [self.report_job, *self.quick_jobs.values()]}
        if path == "/report-jobs/" + self.report_job["id"]:
            return 200, self.report_job
        if path.removeprefix("/report-jobs/") in self.quick_jobs:
            # 模拟服务：一键生成的作业第一次轮询即完成，给出草稿
            job = self.quick_jobs[path.removeprefix("/report-jobs/")]
            if job["status"] == "generating":
                draft = example("report-job")["draft"]
                job.update(status="draft", draft=draft["draft"], message="草稿已生成，请检查后验收。")
            return 200, job
        if path == "/session":
            return 200, example("session")["responses"]["session"]
        if path == "/analyses":
            return 200, {"analyses": list(reversed(self.saved.values()))}
        analysis_id = path.removeprefix("/analyses/")
        if path.startswith("/analyses/") and analysis_id in self.saved:
            return 200, self.saved[analysis_id]
        if path.startswith("/sync-jobs/"):
            job = self.jobs.get(path.removeprefix("/sync-jobs/"))
            if job:
                job["status"] = "no_changes"
                job["resultVersion"] = self.version
                job["message"] = "模拟更新完成，数据没有变化。"
                return 200, job
        raise ApiError(404, "NOT_FOUND", "没有该资源。")

    def post(self, path, payload, key):
        if not key or len(key) > 128:
            raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        cache_key = (path, key)
        if cache_key in self.requests:
            old_digest, response = self.requests[cache_key]
            if old_digest != digest:
                raise ApiError(409, "IDEMPOTENCY_CONFLICT", "同一键对应了不同的请求。")
            return response

        fx = example("friends")
        if path == "/session/register":
            ok = (set(payload) == {"invite", "username", "password"} and all(isinstance(payload[k], str) for k in payload)
                  and 8 <= len(payload["invite"]) and len(payload["password"]) >= 10
                  and payload["username"].replace(".", "").replace("_", "").replace("-", "").isalnum()
                  and 3 <= len(payload["username"]) <= 32)
            if not ok:
                raise ApiError(400, "BAD_REQUEST", "注册信息格式不对。")
            if payload["invite"] == fx["register"]["fullInvite"]:
                response = 202, fx["register"]["pending"]
            elif payload["invite"] == fx["register"]["request"]["invite"]:
                response = 200, example("session")["responses"]["passwordSession"]
            else:
                raise ApiError(401, "UNAUTHENTICATED", "邀请链接无效、已过期或已经用过，请向管理员要一个新的。")
            self.requests[cache_key] = (digest, response)
            return response
        if path == "/me/settings":
            if set(payload) != {"aiConsent"} or not isinstance(payload["aiConsent"], bool):
                raise ApiError(400, "BAD_REQUEST", "只接受 aiConsent。")
            self.me["aiConsent"] = self.member["aiConsent"] = payload["aiConsent"]
            return 200, self.me
        if path == "/me/password":
            raise ApiError(409, "INVALID_STATE", "这个账号的密码由管理员在 Vercel 里管理，不能在网页上改。")
        if path == "/me/delete":
            if payload.get("confirm") != fx["delete"]["request"]["confirm"]:
                raise ApiError(400, "BAD_REQUEST", "请输入“删除我的账本”确认。")
            raise ApiError(403, "FORBIDDEN", "这个账号不能在网页上删除。")
        if path == "/me/requests":
            if set(payload) - {"kind", "note"} or payload.get("kind") != "bank":
                raise ApiError(400, "BAD_REQUEST", "只接受 kind=bank 和可选的 note。")
            raise ApiError(400, "BAD_REQUEST", "你的账号没有银行数量限制。")
        if path == "/admin/invites":
            if payload != {}:
                raise ApiError(400, "BAD_REQUEST", "请求体必须是空对象。")
            response = 201, fx["invite"]
            self.requests[cache_key] = (digest, response)
            return response
        if path.startswith("/admin/users/") and path.rsplit("/", 1)[-1] in ("disable", "enable"):
            return 204, None
        if path.startswith("/admin/users/") and path.endswith("/banks"):
            limit = payload.get("limit")
            if set(payload) != {"limit"} or isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 20:
                raise ApiError(400, "BAD_REQUEST", "limit 需要是 0–20 的整数。")
            return 204, None
        if path.startswith("/admin/users/") and path.endswith("/reset-link"):
            if payload != {}:
                raise ApiError(400, "BAD_REQUEST", "请求体必须是空对象。")
            return 201, fx["resetLink"]
        if path == "/session/reset":
            if set(payload) != {"code", "password"} or not isinstance(payload.get("password"), str) or len(payload["password"]) < 10:
                raise ApiError(400, "BAD_REQUEST", "需要 code 和至少 10 位的新密码。")
            if payload["code"] != fx["reset"]["request"]["code"]:
                raise ApiError(401, "UNAUTHENTICATED", "重置链接无效、已过期或已经用过，请向管理员要一个新的。")
            return 200, example("session")["responses"]["passwordSession"]
        if path.startswith("/admin/requests/") and path.rsplit("/", 1)[-1] in ("approve", "reject"):
            rid = path.split("/")[3]
            for r in self.access:
                if r["id"] == rid:
                    if r["status"] != "pending":
                        raise ApiError(409, "INVALID_STATE", "这个申请已经处理过了。")
                    r.update(status="approved" if path.endswith("approve") else "rejected", decidedAt="2026-03-07T18:30:00Z")
                    return 200, r
            raise ApiError(404, "NOT_FOUND", "没有这个申请。")
        if path == "/assistant/messages":
            msgs = payload.get("messages")
            if (set(payload) != {"messages"} or not isinstance(msgs, list) or not 1 <= len(msgs) <= 20
                    or any(not isinstance(m, dict) or set(m) != {"role", "content"} or m.get("role") not in ("user", "assistant")
                           or not isinstance(m.get("content"), str) or not 1 <= len(m["content"]) <= 2000 for m in msgs)
                    or msgs[-1]["role"] != "user"):
                raise ApiError(400, "BAD_REQUEST", "对话格式不正确。")
            response = 200, example("assistant")["response"]
            self.requests[cache_key] = (digest, response)
            return response
        if path == "/subscriptions/marks":
            allowed = {"action", "key", "name", "cadence", "amountCents"}
            amount = payload.get("amountCents")
            if (set(payload) - allowed or payload.get("action") not in ("stopped", "active", "ignore")
                    or not (payload.get("key") or payload.get("name"))
                    or payload.get("cadence") not in (None, "monthly", "annual")
                    or (amount is not None and (not isinstance(amount, int) or isinstance(amount, bool) or amount < 1))):
                raise ApiError(400, "BAD_REQUEST", "标记格式不正确。")
            mark = {**example("subscription-mark")["response"]["mark"], "action": payload["action"],
                    "key": (payload.get("key") or payload["name"]).lower(), "name": payload.get("name"),
                    "cadence": payload.get("cadence"), "amountCents": amount}
            response = 200, {"mark": mark, "version": self.version}   # 模拟服务不改动固定订阅样例
            self.requests[cache_key] = (digest, response)
            return response
        if path == "/sync-jobs":
            connection_id = payload.get("connectionId")
            mode = payload.get("mode", "refresh")
            if set(payload) - {"connectionId", "mode"} or mode not in ("refresh", "pull"):
                raise ApiError(400, "BAD_REQUEST", "只接受 connectionId 和 mode（refresh 或 pull）。")
            if connection_id not in ("demo-a", "demo-b"):
                raise ApiError(404, "NOT_FOUND", "没有该连接。")
            if connection_id == "demo-b" and mode == "refresh":
                raise ApiError(409, "UNSUPPORTED", "该连接不支持按需请求更新。")
            item = {
                "id": self.next_id("job"), "connectionId": connection_id, "status": "queued",
                "previousVersion": self.version, "resultVersion": None, "message": None,
            }
            if mode == "pull":  # 模拟服务：只取已有数据，固定样例没有变化
                item.update(status="no_changes", resultVersion=self.version, message="已取得最新数据，没有变化。")
            self.jobs[item["id"]] = item
            response = 202, item.copy()
        elif path == "/analysis/ask":
            self.require_version(payload.get("version"))
            if "reportId" in payload and payload["reportId"] != example("reports")["reports"][0]["id"]:
                raise ApiError(404, "NOT_FOUND", "没有该报告。")
            answer = example("answer")
            if payload.get("question") != answer["question"]:
                raise ApiError(503, "AI_UNAVAILABLE", "模拟服务仅提供契约中预设问题的回答。")
            answer["id"] = self.next_id("answer")
            self.answers[answer["id"]] = answer
            response = 200, answer
        elif path == "/session/link":
            if set(payload) != {"email"} or not isinstance(payload["email"], str) or "@" not in payload["email"]:
                raise ApiError(400, "BAD_REQUEST", "需要 email。")
            response = 202, example("session")["responses"]["link"]   # 不透露邮箱是否被允许
        elif path == "/session/verify":
            token = payload.get("token")
            if set(payload) != {"token"} or not isinstance(token, str) or not 16 <= len(token) <= 256:
                raise ApiError(400, "BAD_REQUEST", "令牌格式错误。")
            if token != example("session")["request"]["verify"]["token"] or self.login_token_used:
                raise ApiError(401, "UNAUTHENTICATED", "登录链接无效、已过期或已使用，请重新获取。")
            self.login_token_used = True
            response = 200, example("session")["responses"]["session"]
        elif path == "/evidence/token":
            if payload != {}:
                raise ApiError(400, "BAD_REQUEST", "请求体必须是空对象。")
            self.evidence_token = True
            response = 201, example("evidence-token")["issued"]
        elif path == "/widget/token":
            if payload != {}:
                raise ApiError(400, "BAD_REQUEST", "请求体必须是空对象。")
            self.widget_token = True
            response = 201, example("widget-token")["issued"]
        elif path == "/session/password":
            if set(payload) != {"username", "password"} or not all(isinstance(payload[k], str) and payload[k] for k in payload):
                raise ApiError(400, "BAD_REQUEST", "需要 username 和 password。")
            if payload != example("session")["request"]["password"]:
                raise ApiError(401, "UNAUTHENTICATED", "用户名或密码不对。")
            response = 200, example("session")["responses"]["passwordSession"]
        elif path == "/connections/link-token":
            response = 201, self.link_token(payload)
        elif path == "/connections/exchange":
            response = 202, self.complete_link(payload)
        elif path == "/report-jobs":
            if set(payload) != {"range"} or payload["range"] not in ("last7", "month_to_date"):
                raise ApiError(400, "BAD_REQUEST", "只接受 range（last7 或 month_to_date）。")
            response = 202, self.quick_report(payload["range"])
        elif path.startswith("/report-jobs/"):
            response = self.report_job_action(path, payload)
        elif path == "/analyses":
            answer = self.answer_to_save(payload)
            self.saved[answer["id"]] = answer
            response = 201, answer
        else:
            raise ApiError(404, "NOT_FOUND", "没有该资源。")
        self.requests[cache_key] = digest, response
        return response

    def quick_report(self, range_):
        """模拟服务：一键生成立即返回生成中的作业（截止到合成数据的报告日）。"""
        dashboard = example("dashboard")
        period = dashboard["week"]["period"] if range_ == "last7" else dashboard["month"]["period"]
        job = dict(example("report-job")["plan"])
        job.update(id="demo-rj-quick-" + range_, kind="weekly" if range_ == "last7" else "monthly", period=period,
                   status="generating", message="已放行，正在同步并生成草稿。")
        self.quick_jobs[job["id"]] = dict(job)
        return job

    def report_job_action(self, path, payload):
        """模拟服务：放行立即得到草稿（真实服务可能先返回 generating），验收冻结为新报告。"""
        job_id, _, action = path.removeprefix("/report-jobs/").partition("/")
        if job_id != self.report_job["id"] or action not in ("authorize", "approve"):
            raise ApiError(404, "NOT_FOUND", "没有该报告作业。")
        if payload:
            raise ApiError(400, "BAD_REQUEST", "放行与验收不接受参数，请传空对象。")
        sample = example("report-job")
        if action == "authorize":
            if self.report_job["status"] not in ("plan_pending", "draft", "check_failed", "frozen"):
                raise ApiError(409, "INVALID_STATE", "该作业正在生成或已被取代，不能放行。")
            self.report_job = dict(sample["draft"])
            return 202, self.report_job
        if self.report_job["status"] != "draft":
            raise ApiError(409, "INVALID_STATE", "只有草稿可以验收。")
        self.report_job = dict(sample["frozen"])
        report = sample["report"]
        self.frozen_reports[report["header"]["id"]] = report
        return 200, self.report_job

    def link_token(self, payload):
        if set(payload) - {"connectionId"}:
            raise ApiError(400, "BAD_REQUEST", "只接受 connectionId。")
        connection_id = payload.get("connectionId")
        if connection_id is None:
            return example("link-token")["create"]["response"]
        if connection_id not in self.connections:
            raise ApiError(404, "NOT_FOUND", "没有该连接。")
        if self.connections[connection_id] != "plaid":
            raise ApiError(409, "UNSUPPORTED", "该连接不是银行授权连接，无法重新授权。")
        return {**example("link-token")["update"]["response"], "connectionId": connection_id}

    def complete_link(self, payload):
        keys = set(payload)
        if keys == {"publicToken"}:
            token = payload["publicToken"]
            if token != "public-sandbox-demo" or token in self.used_public_tokens:
                raise ApiError(400, "BAD_REQUEST", "public token 无效、过期或已使用，请重新打开 Link。")
            self.used_public_tokens.add(token)
            connection = dict(example("link-result")["create"]["response"]["connection"])
            self.connections[connection["id"]] = "plaid"
        elif keys == {"connectionId"}:
            connection_id = payload["connectionId"]
            if connection_id not in self.connections:
                raise ApiError(404, "NOT_FOUND", "没有该连接。")
            if self.connections[connection_id] != "plaid":
                raise ApiError(409, "UNSUPPORTED", "该连接不是银行授权连接，无法重新授权。")
            institution = {"demo-a": "示例银行 A", "demo-c": "示例银行 C"}[connection_id]
            connection = {"id": connection_id, "institution": institution, "status": "syncing"}
        else:
            raise ApiError(400, "BAD_REQUEST", "需要 publicToken 或 connectionId 之一。")
        job = {"id": self.next_id("job"), "connectionId": connection["id"], "status": "queued",
               "previousVersion": self.version, "resultVersion": None, "message": None}
        self.jobs[job["id"]] = job
        return {"connection": connection, "job": job.copy()}

    def answer_to_save(self, payload):
        if "answerId" in payload:
            answer = self.answers.get(payload["answerId"])
            if not answer:
                raise ApiError(404, "NOT_FOUND", "没有可保存的回答。")
            return answer
        self.require_version(payload.get("version"))
        required = ("question", "answer", "period", "evidence")
        if payload.get("origin") != "chatgpt" or not all(k in payload for k in required):
            raise ApiError(400, "BAD_REQUEST", "需要选定问答、期间及证据。")
        if not isinstance(payload["period"], dict) or not isinstance(payload["evidence"], list):
            raise ApiError(400, "BAD_REQUEST", "期间或证据格式不正确。")
        return {**payload, "id": self.next_id("saved")}

    def delete(self, path):
        if path == "/session":
            return 204, None
        if path == "/evidence/token":
            self.evidence_token = False
            return 204, None
        if path == "/widget/token":
            self.widget_token = False
            return 204, None
        if path.startswith("/subscriptions/marks/") and len(path) > len("/subscriptions/marks/"):
            return 204, None
        if path.startswith("/admin/invites/") and len(path) > len("/admin/invites/"):
            return 204, None
        if path.startswith("/connections/"):
            connection_id = path.removeprefix("/connections/")
            if connection_id not in self.connections:
                raise ApiError(404, "NOT_FOUND", "没有该连接。")
            del self.connections[connection_id]  # 模拟服务不改动固定看板样例
            return 204, None
        analysis_id = path.removeprefix("/analyses/")
        if path.startswith("/analyses/") and analysis_id in self.saved:
            del self.saved[analysis_id]
            return 204, None
        raise ApiError(404, "NOT_FOUND", "没有该条已存分析。")


class Handler(BaseHTTPRequestHandler):
    def handle_request(self):
        try:
            target = urlsplit(self.path)
            if not target.path.startswith(PREFIX + "/"):
                raise ApiError(404, "NOT_FOUND", "接口路径不存在。")
            path = target.path[len(PREFIX):]
            scenario = self.headers.get("X-Demo-Scenario")
            if scenario == "signed-out":
                raise ApiError(401, "UNAUTHENTICATED", "请先登录。")
            if scenario == "forbidden":
                raise ApiError(403, "FORBIDDEN", "当前身份无权限。")
            if scenario == "ai-unavailable" and path in ("/analysis/ask", "/assistant/messages"):
                raise ApiError(503, "AI_UNAVAILABLE", "问答入口暂不可用。")
            if scenario == "link-unavailable" and path.startswith("/connections/"):
                raise ApiError(503, "SOURCE_UNAVAILABLE", "暂不能连接银行。")
            if self.command == "GET":
                status, body = self.server.service.get(path, parse_qs(target.query, keep_blank_values=True), scenario)
            elif self.command == "DELETE":
                status, body = self.server.service.delete(path)
            else:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 65536:
                    raise ApiError(400, "BAD_REQUEST", "需要有效的 JSON 请求体。")
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ApiError(400, "BAD_REQUEST", "请求体应为 JSON 对象。")
                status, body = self.server.service.post(path, payload, self.headers.get("Idempotency-Key"))
        except ApiError as error:
            status, body = error.status, {"code": error.code, "message": str(error)}
        except (TypeError, ValueError, UnicodeError):
            status, body = 400, {"code": "BAD_REQUEST", "message": "请求数据格式有误。"}
        data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Cache-Control", "private, no-store")
        if status == 200 and self.command == "POST" and target.path in (PREFIX + "/session/verify", PREFIX + "/session/password"):
            self.send_header("Set-Cookie", "finance_session=demo-session; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=1209600")
        if status == 204 and self.command == "DELETE" and target.path == PREFIX + "/session":
            self.send_header("Set-Cookie", "finance_session=; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=0")
        if body is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = handle_request
    do_POST = handle_request
    do_DELETE = handle_request

    def log_message(self, format, *args):
        pass


def create_server(port):
    server = HTTPServer(("127.0.0.1", port), Handler)
    server.service = DemoService()
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4100)
    with create_server(parser.parse_args().port) as server:
        print(f"合成数据 API  http://127.0.0.1:{server.server_port}{PREFIX}", flush=True)
        server.serve_forever()
