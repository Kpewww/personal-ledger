// 运行：在一个临时目录 `npm i @neon/ai-sdk-provider ai`，把本文件拷过去，
// 载入仓库根目录 .env.local（已被 .gitignore 忽略），再执行 `node neon_ai_gateway_check.mjs [模型]`。
// 走代理的环境里加 NODE_USE_ENV_PROXY=1。
// Lists the models on the branch's Neon AI Gateway and makes one short call with Neon's AI SDK provider.
// Reads NEON_AI_GATEWAY_BASE_URL and NEON_AI_GATEWAY_TOKEN from the environment; never prints the token.
import { neon } from "@neon/ai-sdk-provider";
import { generateText } from "ai";

const base = process.env.NEON_AI_GATEWAY_BASE_URL;
const token = process.env.NEON_AI_GATEWAY_TOKEN;
if (!base || !token) throw new Error("NEON_AI_GATEWAY_BASE_URL / NEON_AI_GATEWAY_TOKEN missing");

const res = await fetch(`${base}/v1/models`, { headers: { Authorization: `Bearer ${token}` } });
if (!res.ok) throw new Error(`GET /v1/models -> HTTP ${res.status}`);
const ids = ((await res.json()).data ?? []).map((m) => m.id).sort();
console.log(`models on this branch (${ids.length}):`);
console.log(ids.join(", "));

const model = process.argv[2] ?? "gpt-6-1-sol";
const { text, usage } = await generateText({
  model: neon(model),
  prompt: "用一句中文回答：Neon AI Gateway 是什么？不超过 30 个字。",
});
console.log(`\n${model} replied: ${text.trim()}`);
console.log(`tokens: in ${usage?.inputTokens ?? "?"}, out ${usage?.outputTokens ?? "?"}`);
