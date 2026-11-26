# 小飞鱼 Desktop 原生桌面端（Windows / macOS / Linux）

基于 Electron 封装的「小飞鱼」原生桌面应用：
- 完整保留 `https://your-domain.example.com/` 的所有功能（私聊、小客厅、动态墙、公告、反馈、语音/图片/视频、实时 WebSocket），服务端升级自动生效。
- **系统托盘后台驻留**：点击关闭按钮自动最小化到托盘，保持后台 WebSocket 实时连接（`backgroundThrottling: false`）。
- **原生系统推送**：通过 `window.DLNativeBridge` 桥接 Windows / macOS / Linux 系统级通知，点击通知自动唤起窗口并跳转到对应频道（私聊/小客厅/动态墙/公告）。
- **外链安全分流**：动态墙中的 B站 / YouTube / X / 网页链接自动在系统默认浏览器打开。

## 运行与打包
```bash
npm install
# 开发模式运行
npm start
# 打包 Windows 便携版 .exe
npm run build:win
# 打包 Windows 安装包
npm run build:win-nsis
# 打包 macOS .dmg
npm run build:mac
# 打包 Linux .AppImage
npm run build:linux
```
