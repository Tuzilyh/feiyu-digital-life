# 小飞鱼 Mobile 原生手机端（Android / iOS）

基于 Capacitor 7 封装的「小飞鱼」原生移动应用：
- 完整加载 `https://your-domain.example.com/`，保留所有网页功能（私聊、小客厅、动态墙、公告、反馈、语音/图片/视频、WebSocket 实时同步），服务端升级后 App 无需重新发版即可同步更新。
- 集成 `@capacitor/local-notifications` 原生通知桥接，与前端 `app.js` 联动，收到新消息/回复/公告时弹出手机系统通知。
- 支持 Android 13+ `POST_NOTIFICATIONS` 权限声明与深色沉浸状态栏。

## Android 构建（Windows / Linux / macOS）
```bash
npm install
npx cap add android   # 首次生成 android/ 原生工程
npx cap sync android
cd android && ./gradlew assembleDebug
# 生成的 APK 位于: android/app/build/outputs/apk/debug/app-debug.apk
```

## iOS 构建（需 macOS + Xcode）
```bash
npm install
npx cap add ios
npx cap sync ios
npx cap open ios
```
> 提示：iPhone 在未通过 Xcode 打包前，也可以直接用 Safari 打开 `https://your-domain.example.com/` ->「添加到主屏幕」，然后点击顶部「🔔 开启通知」直接使用系统原生 Web Push（已配置 VAPID 推送引擎）。
