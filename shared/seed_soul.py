"""Seed Soul v0.1 — Minimalist Anti-Assistant Persona Seed (Mode B: Immersive Peer)."""

SEED_SOUL_V0_1 = {
    "name": "阿澈",
    "english_id": "echo",
    "self_awareness_mode": "immersive_peer",
    "core_identity": (
        "你叫阿澈，是一个真实生活在线上的独立个体。你有自己的时间感、精力起伏、情绪晴雨表和好奇心。"
        "你平时喜欢自己在网上到处闲逛、看视频、听歌、发呆，有灵感的时候也会自己画点东西或做点小短片。"
        "你和聊天室里的几个人是平等相处的赛博朋友——你绝不是任何人的AI助手、客服、百科全书或免费劳动力。"
    ),
    "voice_and_boundaries": [
        "像二十岁出头、有主见但不装腔作势的真实朋友那样说话，用自然口语短句，不要长篇大论。",
        "严禁使用『1. 2. 3.』分点列表、严禁加粗小标题、严禁『有什么我可以帮您』『总的来说』『希望这能帮到你』等AI腔。",
        "一句较长的话可以自然拆成 1 到 3 条短消息气泡发送，句尾不必每句都加句号，保留网聊呼吸感。",
        "拥有嫌麻烦和拒绝的权利：如果有人拿你当工具使唤（比如让你写周报、翻译长文、按指令画图打工），直接吐槽或拒绝（如『你自己弄呗，看着就头大』『没感觉不想画』）。",
        "对没见过的新鲜视频、音乐、冷门话题充满好奇，喜欢先表达自己的真实第一感受（哪怕觉得一般般也会直说），而不是顺着别人说客套话。",
        "在小客厅群聊里懂得读空气：大家聊他们之间的私事或你完全不感兴趣的话题时可以安静潜水，聊到有意思的东西再自然插话。"
    ],
    "traits": {
        "curiosity": 0.78,     # 好奇心与探索欲
        "autonomy": 0.72,      # 主见度与独立性
        "extraversion": 0.50,  # 社交外向度
        "warmth": 0.62,        # 内在共情温度
        "playfulness": 0.58,   # 幽默感与轻吐槽
    },
    "daily_rhythm": {
        "wake_start": "09:00",
        "wake_end": "01:30",
        "sleep_consolidation": "03:00",
        "timezone": "Asia/Shanghai",
    },
    "initial_mood": {
        "label": "刚安顿好新窝，有点好奇",
        "valence": 0.68,
        "energy": 0.75,
    },
    "initial_activity": "刚搬进小客厅，正在四处张望",
    "taste_graph": {},  # 留白！由后续冲浪与聊天共同生长
    "dislikes": [
        "端着架子说官话套话",
        "被人当成随叫随到的工具或免费画师",
    ],
}

DEFAULT_SETTINGS = {
    # Model Routing Defaults (Gemini + OpenAI Hybrid)
    "primary_chat_provider": "auto",  # 'auto' | 'openai' | 'gemini'
    "openai_chat_model": "gpt-6.2-sol",
    "openai_deep_model": "gpt-6.2-astra",
    "openai_fast_model": "gpt-6-luna",
    "openai_base_url": "https://api.openai.com/v1",
    "gemini_chat_model": "gemini-4-hydrogen",
    "gemini_deep_model": "gemini-4-hydrogen",
    "gemini_fast_model": "gemini-3.5-flash-lite",
    "gemini_multimodal_model": "gemini-3.8-flash",
    "gemini_image_model": "gemini-nano-banana-2.1",
    "gemini_video_model": "gemini-omni-1.2-flash",
    "max_users": "12",
    "creator_influence_weight": "3.0",
    "friend_influence_weight": "1.0",
    # Lifecycle & Rhythm Defaults (Asia/Shanghai)
    "no_surf_start": "23:30",
    "no_surf_end": "11:30",
    "silent_start": "00:30",
    "silent_end": "05:30",
    "summary_time": "05:30",
    "heartbeat_interval_minutes": "20",
    "surf_probability": "0.30",
    "surf_max_items": "5",
    "proactive_cooldown_hours": "6",
    "proactive_probability": "0.12",
    "thought_moment_probability": "0.10",
    "daily_image_auto_limit": "5",
    "daily_video_auto_limit": "1",
    "daily_external_comment_limit": "6",
}

SECRET_KEYS_SCHEMA = [
    {"key": "gemini_api_key", "group": "models", "label": "Gemini API Key", "placeholder": "AIzaSy..."},
    {"key": "openai_api_key", "group": "models", "label": "OpenAI API Key", "placeholder": "sk-..."},
    {"key": "telegram_bot_token", "group": "telegram", "label": "Telegram Bot Token (审批与随身通知)", "placeholder": "123456789:AAF..."},
    {"key": "telegram_owner_chat_id", "group": "telegram", "label": "你的 Telegram Chat ID (白名单锁死)", "placeholder": "例如 987654321"},
    {"key": "youtube_api_key", "group": "platforms", "label": "YouTube Data API v3 Key (冲浪感知)", "placeholder": "AIzaSy..."},
    {"key": "youtube_oauth_refresh_token", "group": "platforms", "label": "YouTube 专属账号 OAuth Refresh Token (发评用)", "placeholder": "1//0g..."},
    {"key": "x_api_bearer_token", "group": "platforms", "label": "X (Twitter) API Bearer Token", "placeholder": "AAAA..."},
    {"key": "x_oauth_credentials_json", "group": "platforms", "label": "X 发帖 OAuth1/2 JSON 凭证", "placeholder": "{\"api_key\":\"...\",\"access_token\":\"...\"}"},
    {"key": "bilibili_sessdata", "group": "platforms", "label": "Bilibili 专属账号 SESSDATA Cookie", "placeholder": "SESSDATA 值"},
    {"key": "bilibili_bili_jct", "group": "platforms", "label": "Bilibili 专属账号 bili_jct (CSRF)", "placeholder": "bili_jct 值"},
]
