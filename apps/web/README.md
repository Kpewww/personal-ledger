# 前端工作区

手机和桌面共用 Next.js + TypeScript 看板。总览、订阅和报告从同源 `/api/v1` 读取。两张 React 图表使用 SVG 路径绘制，支持鼠标、触摸及键盘。

在仓库根目录运行 `python3 tools/mock_api.py`。另开终端，进入 `apps/web`，用 Node 22.12+ 或 24 执行 `npm ci` 和 `npm run dev -- --hostname 127.0.0.1`，打开终端显示的本地地址。演示模式从模拟服务读取已提交的合成样例。接 CC 的服务时，设 `FINANCE_API_ORIGIN=http://127.0.0.1:8000` 后重启开发服务器；生产构建前设置该变量。

生产构建用 `npm run build`，本地验证用 `npm start -- --hostname 127.0.0.1`。在独立私有 HTTPS 环境中，iPhone Safari 可通过分享菜单添加到主屏幕。生产 Service Worker 仅缓存静态离线提示页。真实数据接入前仍需验证后端本人登录和设备端访问。

浏览器回归用 `npx playwright install chromium` 后运行 `npm test`。测试会启动独立的模拟 API 和开发服务器，使用 4317、4318 端口；可用 `CHROMIUM_PATH` 指向本机 Chromium。根目录 `python3 tools/check_contract.py` 用于核对契约。
