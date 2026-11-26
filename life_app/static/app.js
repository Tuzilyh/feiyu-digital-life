if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

const state = {
  me: null,
  soul: { name: "阿澈", mood: "平静", activity_status: "" },
  members: {},
  activeView: "dm", // 'dm' | 'group' | 'moments' | 'announcements' | 'feedback'
  dmMessages: [],
  groupMessages: [],
  moments: [],
  announcements: [],
  myFeedbacks: [],
  drafts: { dm: "", group: "" },
  pendingAttachmentsByRoom: { dm: [], group: [] },
  momentDrafts: {},
  ws: null,
};

function currentChatRoom() {
  return state.activeView === "group" ? "group" : "dm";
}

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (opts.body && !(opts.body instanceof FormData) && typeof opts.body === "object") {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, Object.assign({}, opts, { headers }));
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `请求异常 (${res.status})`);
  return data;
}

function escapeHtml(s) {
  return (s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function linkify(text) {
  const safe = escapeHtml(text);
  return safe.replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noopener" style="color:#9ec1ff;text-decoration:underline;">$1</a>');
}

// --- Auth Switch ---
document.getElementById("tab-login").addEventListener("click", () => {
  document.getElementById("tab-login").classList.add("active");
  document.getElementById("tab-register").classList.remove("active");
  document.getElementById("login-form").classList.remove("hidden");
  document.getElementById("register-form").classList.add("hidden");
});

document.getElementById("tab-register").addEventListener("click", () => {
  document.getElementById("tab-register").classList.add("active");
  document.getElementById("tab-login").classList.remove("active");
  document.getElementById("register-form").classList.remove("hidden");
  document.getElementById("login-form").classList.add("hidden");
});

document.getElementById("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errEl = document.getElementById("l-err");
  errEl.classList.add("hidden");
  try {
    await api("/api/auth/login", {
      method: "POST",
      body: {
        username: document.getElementById("l-username").value,
        password: document.getElementById("l-password").value,
      },
    });
    await initApp();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
});

const regPwInput = document.getElementById("r-password");
regPwInput?.addEventListener("input", () => {
  const v = regPwInput.value || "";
  regPwInput.setCustomValidity(v.length > 0 && v.length < 6 ? "密码至少需要 6 位" : "");
});

document.getElementById("register-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errEl = document.getElementById("r-err");
  errEl.classList.add("hidden");
  const pw = document.getElementById("r-password").value || "";
  if (pw.length < 6) {
    errEl.textContent = "密码至少需要 6 位";
    errEl.classList.remove("hidden");
    document.getElementById("r-password").focus();
    return;
  }
  try {
    await api("/api/auth/register", {
      method: "POST",
      body: {
        username: document.getElementById("r-username").value,
        display_name: document.getElementById("r-display").value,
        password: pw,
        invite_code: document.getElementById("r-invite").value,
      },
    });
    await initApp();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
});

async function handleLogout() {
  if (!confirm("确定要退出当前账号吗？")) return;
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  location.replace("/");
}

document.getElementById("btn-logout").addEventListener("click", handleLogout);
document.getElementById("btn-logout-mobile")?.addEventListener("click", handleLogout);

// --- Navigation & URL View Sync ---
function syncViewToUrl(view) {
  try {
    const target = view === "dm" ? "/" : `/?view=${encodeURIComponent(view)}`;
    if (location.pathname + location.search !== target) {
      if (window.Capacitor) {
        history.replaceState({ view }, "", target);
      } else {
        history.pushState({ view }, "", target);
      }
    }
  } catch (_) {}
}

function switchActiveView(view, opts = {}) {
  const { syncUrl = true } = opts;
  const inputEl = document.getElementById("msg-input");
  if (inputEl && (state.activeView === "dm" || state.activeView === "group")) {
    state.drafts[state.activeView] = inputEl.value;
  }
  state.activeView = view;
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  if (view === "dm") document.getElementById("badge-dm").classList.add("hidden");
  if (view === "group") document.getElementById("badge-group").classList.add("hidden");
  if (view === "announcements") document.getElementById("badge-ann").classList.add("hidden");
  if (view === "feedback") document.getElementById("badge-fb").classList.add("hidden");
  if (syncUrl) syncViewToUrl(view);
  renderStage();
}

document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    switchActiveView(btn.dataset.view, { syncUrl: true });
  });
});

function updateSoulChrome() {
  const ch = (state.soul.name || "澈").slice(-1);
  document.getElementById("rail-soul-avatar").textContent = ch;
  document.getElementById("rail-soul-name").textContent = state.soul.name;
  document.getElementById("rail-soul-mood").textContent = state.soul.mood || "在线";
  document.getElementById("btn-at-soul").textContent = `@${state.soul.name}`;
  document.getElementById("moments-soul-name").textContent = `${state.soul.name}的日常与作品墙`;

  if (state.activeView === "dm") {
    document.getElementById("header-title").textContent = `与 ${state.soul.name} 私聊`;
    document.getElementById("header-sub").textContent = `${state.soul.activity_status || "在线"} · 心情：${state.soul.mood}`;
  } else if (state.activeView === "group") {
    const cnt = Object.keys(state.members).length;
    document.getElementById("header-title").textContent = `🛋️ 小客厅 (${cnt} 位朋友 + ${state.soul.name})`;
    document.getElementById("header-sub").textContent = `${state.soul.name} 当前状态：${state.soul.activity_status}`;
  } else if (state.activeView === "moments") {
    document.getElementById("header-title").textContent = `✨ ${state.soul.name}的动态与画廊`;
    document.getElementById("header-sub").textContent = "记录冲浪看到的怪东西与心血来潮的作品";
  } else if (state.activeView === "announcements") {
    document.getElementById("header-title").textContent = "📢 小窝公告栏";
    document.getElementById("header-sub").textContent = "更新日志与站长通知";
  } else {
    document.getElementById("header-title").textContent = "📮 意见反馈箱";
    document.getElementById("header-sub").textContent = "给站长的私密建议、问题反馈或留言";
  }
}

function renderMessageElement(m) {
  const isMe = m.sender_type === "user" && m.sender_user_id === state.me.id;
  const isSoul = m.sender_type === "soul";
  const row = document.createElement("div");
  row.className = `msg-row ${isMe ? "me" : "other"}`;
  row.dataset.msgId = m.id;

  const memberColor = (m.sender_user_id && state.members[m.sender_user_id]?.avatar_color) || "#6c8eef";
  const avatarChar = isSoul ? (state.soul.name || "澈").slice(-1) : (m.sender_name || "?").slice(0, 1);
  const timeStr = m.created_at ? new Date(m.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";

  let attsHtml = "";
  if (m.attachments && m.attachments.length) {
    attsHtml = `<div class="att-grid">${m.attachments.map((a) => {
      if (a.kind === "image") return `<img class="att-img zoomable-img" data-full-src="${escapeHtml(a.url)}" src="${escapeHtml(a.url)}" alt="图片" style="cursor:zoom-in;" />`;
      if (a.kind === "audio") return `<div><div style="font-size:12px;color:var(--muted);margin-bottom:3px;">🎵 ${escapeHtml(a.original_name)}</div><audio class="att-audio" controls src="${a.url}"></audio></div>`;
      if (a.kind === "video") return `<video class="att-video" controls preload="metadata" src="${a.url}"></video>`;
      return `<a href="${a.url}" target="_blank">${escapeHtml(a.original_name)}</a>`;
    }).join("")}</div>`;
  }

  let linkHtml = "";
  if (m.link_meta && m.link_meta.url) {
    const lm = m.link_meta;
    linkHtml = `
      <a class="link-card" href="${escapeHtml(lm.url)}" target="_blank" rel="noopener">
        ${lm.thumbnail ? `<img src="${escapeHtml(lm.thumbnail)}" referrerpolicy="no-referrer" alt="" />` : ""}
        <div>
          <div class="lc-platform">${escapeHtml(lm.platform || "链接")}</div>
          <div class="lc-title">${escapeHtml(lm.title || lm.url)}</div>
          ${lm.author ? `<div class="lc-author">${escapeHtml(lm.author)}</div>` : ""}
        </div>
      </a>
    `;
  }

  row.innerHTML = `
    <div class="msg-avatar ${isSoul ? "soul" : ""}" style="${isSoul ? "" : `background:${memberColor}`}">${escapeHtml(avatarChar)}</div>
    <div class="msg-body">
      <div class="msg-meta">${isMe ? timeStr : `${escapeHtml(m.sender_name)} · ${timeStr}`}</div>
      ${m.content ? `<div class="bubble">${linkify(m.content)}</div>` : ""}
      ${attsHtml}
      <div class="link-slot">${linkHtml}</div>
    </div>
  `;
  return row;
}

function renderStage() {
  updateSoulChrome();
  const chatSec = document.getElementById("chat-section");
  const momSec = document.getElementById("moments-section");
  const annSec = document.getElementById("announcements-section");
  const fbSec = document.getElementById("feedback-section");
  const atBtn = document.getElementById("btn-at-soul");

  chatSec.classList.add("hidden");
  momSec.classList.add("hidden");
  annSec.classList.add("hidden");
  fbSec.classList.add("hidden");

  if (state.activeView === "moments") {
    momSec.classList.remove("hidden");
    document.querySelector("#moments-section .soul-avatar").textContent = (state.soul.name || "鱼").slice(-1);
    renderMoments();
    return;
  }

  if (state.activeView === "announcements") {
    annSec.classList.remove("hidden");
    renderAnnouncements();
    return;
  }

  if (state.activeView === "feedback") {
    fbSec.classList.remove("hidden");
    renderFeedbacks();
    return;
  }

  chatSec.classList.remove("hidden");
  atBtn.classList.toggle("hidden", state.activeView !== "group");

  // Restore room-isolated draft, placeholder & pending attachments
  const room = currentChatRoom();
  const inpEl = document.getElementById("msg-input");
  if (inpEl) {
    inpEl.value = state.drafts[room] || "";
    inpEl.placeholder = room === "group"
      ? `在「小客厅」群聊发言（所有人可见，点 @${state.soul.name} 喊它）…`
      : `发私聊给 ${state.soul.name}，或者直接甩个视频/音乐链接…`;
  }
  renderPendingAttachments();

  const list = document.getElementById("messages-list");
  list.innerHTML = "";
  const msgs = state.activeView === "dm" ? state.dmMessages : state.groupMessages;
  if (!msgs.length) {
    const empty = document.createElement("div");
    empty.className = "sys-notice";
    empty.style.color = "var(--muted)";
    empty.style.borderColor = "var(--border)";
    empty.style.background = "transparent";
    empty.textContent = state.activeView === "dm"
      ? `跟 ${state.soul.name} 打个招呼，或者分享一首歌、一段视频试试吧`
      : "小客厅还没有人说话，随便聊点什么吧";
    list.appendChild(empty);
  } else {
    msgs.forEach((m) => list.appendChild(renderMessageElement(m)));
  }
  list.scrollTop = list.scrollHeight;
}

function renderMomentCommentsHtml(comments) {
  return (comments || []).map((c) => {
    if (c.is_soul) {
      return `<div style="background:rgba(94,139,255,0.1);border-left:2px solid var(--accent);padding:4px 8px;border-radius:6px;margin-top:3px;"><strong style="color:#9ec1ff;">${escapeHtml(c.author)}</strong>${c.reply_to ? ` <span style="color:var(--muted);font-size:12px;">回复 ${escapeHtml(c.reply_to)}</span>` : ""}：${escapeHtml(c.text)} <span style="color:var(--muted);font-size:11px;margin-left:4px;">${escapeHtml(c.time || "")}</span></div>`;
    }
    return `<div><strong>${escapeHtml(c.author)}：</strong>${escapeHtml(c.text)} <span style="color:var(--muted);font-size:11px;margin-left:4px;">${escapeHtml(c.time || "")}</span></div>`;
  }).join("");
}

function updateSingleMomentCard(momentId) {
  const m = state.moments.find((x) => x.id === Number(momentId));
  const card = document.querySelector(`.moment-card[data-mid="${momentId}"]`);
  if (!m || !card) return;
  const liked = (m.likes || []).includes(state.me?.display_name);
  const likeBtn = card.querySelector(`.btn-like[data-mid="${momentId}"]`);
  if (likeBtn) {
    likeBtn.textContent = `${liked ? "❤️" : "🤍"} ${(m.likes || []).length ? m.likes.join("、") : "赞一下"}`;
  }
  const commBox = card.querySelector(".moment-comments");
  if (commBox) {
    commBox.innerHTML = renderMomentCommentsHtml(m.comments || []);
  }
}

function renderMoments() {
  const wrap = document.getElementById("moments-list");
  // Snapshot any live unsent drafts before re-rendering
  wrap.querySelectorAll(".moment-comment-form").forEach((f) => {
    const inp = f.querySelector("input");
    if (inp && f.dataset.mid) {
      if (inp.value) state.momentDrafts[f.dataset.mid] = inp.value;
      else delete state.momentDrafts[f.dataset.mid];
    }
  });
  wrap.innerHTML = "";
  state.moments.forEach((m) => {
    const card = document.createElement("div");
    card.className = "moment-card";
    card.dataset.mid = String(m.id);
    const liked = (m.likes || []).includes(state.me.display_name);
    let mediaHtml = "";
    if (m.media_items && m.media_items.length) {
      mediaHtml = `<div class="att-grid" style="margin-bottom:10px;">${m.media_items.map((item) => {
        if (item.kind === "video") return `<video class="att-video" style="max-width:100%;max-height:360px;" controls preload="metadata" src="${escapeHtml(item.url)}"></video>`;
        return `<img class="att-img zoomable-img" data-full-src="${escapeHtml(item.url)}" style="max-width:100%;max-height:380px;cursor:zoom-in;" src="${escapeHtml(item.url)}" alt="作品" />`;
      }).join("")}</div>`;
    }
    let linkHtml = "";
    if (m.shared_link && m.shared_link.url) {
      const lm = m.shared_link;
      linkHtml = `
        <a class="link-card" style="max-width:100%;margin-bottom:10px;" href="${escapeHtml(lm.url)}" target="_blank" rel="noopener">
          ${lm.thumbnail ? `<img src="${escapeHtml(lm.thumbnail)}" referrerpolicy="no-referrer" alt="" />` : ""}
          <div>
            <div class="lc-platform">${escapeHtml(lm.platform || "冲浪发现")}</div>
            <div class="lc-title">${escapeHtml(lm.title || lm.url)}</div>
            ${lm.author ? `<div class="lc-author">${escapeHtml(lm.author)}</div>` : ""}
          </div>
        </a>
      `;
    }
    const savedDraft = state.momentDrafts[String(m.id)] || "";
    card.innerHTML = `
      <div class="moment-top">
        <span>#${escapeHtml(m.mood_tag || "日常")}</span>
        <span>${new Date(m.created_at).toLocaleString()}</span>
      </div>
      <div class="moment-content">${linkify(m.content)}</div>
      ${mediaHtml}
      ${linkHtml}
      <div class="moment-actions">
        <button type="button" class="btn-like" data-mid="${m.id}">
          ${liked ? "❤️" : "🤍"} ${(m.likes || []).length ? m.likes.join("、") : "赞一下"}
        </button>
      </div>
      <div class="moment-comments">
        ${renderMomentCommentsHtml(m.comments || [])}
      </div>
      <form class="moment-comment-form" data-mid="${m.id}">
        <input type="text" placeholder="留句评论…" value="${escapeHtml(savedDraft)}" required />
        <button type="submit" class="btn-like">发送</button>
      </form>
    `;
    wrap.appendChild(card);
  });

  wrap.querySelectorAll(".btn-like[data-mid]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (btn.disabled) return;
      btn.disabled = true;
      try {
        const mid = Number(btn.dataset.mid);
        const r = await api(`/api/moments/${mid}/like`, { method: "POST" });
        const target = state.moments.find((x) => x.id === mid);
        if (target) target.likes = r.likes;
        updateSingleMomentCard(mid);
      } finally {
        btn.disabled = false;
      }
    });
  });

  wrap.querySelectorAll(".moment-comment-form").forEach((form) => {
    const inp = form.querySelector("input");
    const submitBtn = form.querySelector('button[type="submit"]');
    const midStr = form.dataset.mid;
    inp.addEventListener("input", () => {
      if (inp.value) state.momentDrafts[midStr] = inp.value;
      else delete state.momentDrafts[midStr];
    });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (form.dataset.submitting === "1") return;
      const text = inp.value.trim();
      if (!text) return;
      form.dataset.submitting = "1";
      if (submitBtn) submitBtn.disabled = true;
      inp.value = "";
      delete state.momentDrafts[midStr];
      try {
        const mid = Number(midStr);
        const r = await api(`/api/moments/${mid}/comment`, {
          method: "POST",
          body: { text },
        });
        const target = state.moments.find((x) => x.id === mid);
        if (target) target.comments = r.comments;
        updateSingleMomentCard(mid);
      } catch (err) {
        inp.value = text;
        state.momentDrafts[midStr] = text;
        alert(err.message);
      } finally {
        form.dataset.submitting = "0";
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  });
}

// --- Standalone Announcements & Feedback Renderers ---
function renderAnnouncements() {
  const isOwner = Boolean(state.me?.is_origin_bond);
  document.getElementById("btn-toggle-ann-form").classList.toggle("hidden", !isOwner);

  const annWrap = document.getElementById("pwa-ann-list");
  if (!state.announcements.length) {
    annWrap.innerHTML = `<div class="board-card" style="color:var(--muted);font-size:13.5px;">暂无公告。</div>`;
  } else {
    annWrap.innerHTML = state.announcements.map((a) => `
      <div class="moment-card">
        <div class="moment-top">
          <span>${a.pinned ? '<span class="pin-badge">📌 置顶</span>' : ""}<strong>${escapeHtml(a.title)}</strong></span>
          <span>
            ${escapeHtml(a.author_name)} · ${new Date(a.created_at).toLocaleString()}
            ${isOwner ? `<button class="btn-del-pwa-ann" data-id="${a.id}" style="margin-left:8px;background:none;border:none;color:#f26b6b;cursor:pointer;font-size:12px;">删除</button>` : ""}
          </span>
        </div>
        <div class="moment-content" style="margin-bottom:0;">${linkify(a.content)}</div>
      </div>
    `).join("");

    annWrap.querySelectorAll(".btn-del-pwa-ann").forEach((b) => {
      b.addEventListener("click", async () => {
        if (!confirm("确定删除这条公告吗？")) return;
        await api(`/api/announcements/${b.dataset.id}`, { method: "DELETE" });
        state.announcements = state.announcements.filter((x) => x.id !== Number(b.dataset.id));
        renderAnnouncements();
      });
    });
  }
}

function renderFeedbacks() {
  const fbWrap = document.getElementById("my-fb-list");
  const catLabels = { suggestion: "💡 建议想法", bug: "🐛 问题反馈", note: "💬 留言" };
  const stLabels = { open: "已投递 · 待站长查看", replied: "✅ 站长已回复", resolved: "✅ 已处理完成" };
  if (!state.myFeedbacks.length) {
    fbWrap.innerHTML = `<div class="board-card" style="color:var(--muted);font-size:13px;">你还没有提交过反馈。</div>`;
  } else {
    fbWrap.innerHTML = state.myFeedbacks.map((f) => `
      <div class="moment-card">
        <div class="moment-top">
          <span>${catLabels[f.category] || "反馈"} · ${new Date(f.created_at).toLocaleString()}</span>
          <span style="color:${f.status === "open" ? "var(--muted)" : "var(--ok)"}">${stLabels[f.status] || f.status}</span>
        </div>
        <div class="moment-content" style="margin-bottom:0;">${escapeHtml(f.content)}</div>
        ${f.owner_reply ? `<div class="owner-reply-box"><strong>站长回复：</strong>${linkify(f.owner_reply)}</div>` : ""}
      </div>
    `).join("");
  }
}

document.getElementById("btn-toggle-ann-form").addEventListener("click", () => {
  document.getElementById("owner-ann-form").classList.toggle("hidden");
});

document.getElementById("owner-ann-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const title = document.getElementById("pwa-ann-title").value.trim();
  const content = document.getElementById("pwa-ann-content").value.trim();
  const pinned = document.getElementById("pwa-ann-pinned").checked;
  if (!title || !content) return;
  try {
    const r = await api("/api/announcements", { method: "POST", body: { title, content, pinned } });
    document.getElementById("pwa-ann-title").value = "";
    document.getElementById("pwa-ann-content").value = "";
    document.getElementById("pwa-ann-pinned").checked = false;
    document.getElementById("owner-ann-form").classList.add("hidden");
    if (!state.announcements.some((x) => x.id === r.announcement.id)) {
      state.announcements.unshift(r.announcement);
      state.announcements.sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.id - a.id);
    }
    renderAnnouncements();
  } catch (err) {
    alert(err.message);
  }
});

document.getElementById("fb-submit-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const category = document.getElementById("fb-category").value;
  const content = document.getElementById("fb-content").value.trim();
  if (!content) return;
  try {
    const r = await api("/api/feedbacks", { method: "POST", body: { category, content } });
    document.getElementById("fb-content").value = "";
    state.myFeedbacks.unshift(r.feedback);
    const toast = document.getElementById("fb-ok-toast");
    toast.textContent = "已投递给站长 ✓";
    setTimeout(() => (toast.textContent = ""), 2500);
    renderFeedbacks();
  } catch (err) {
    alert(err.message);
  }
});

// --- Uploads & Sending ---
function renderPendingAttachments() {
  const bar = document.getElementById("pending-atts");
  const room = currentChatRoom();
  const list = state.pendingAttachmentsByRoom[room] || [];
  if (!list.length) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  bar.innerHTML = list.map((a, idx) => `
    <div class="pending-chip">
      <span>${a.kind === "image" ? "🖼️" : (a.kind === "audio" ? "🎵" : "🎬")} ${escapeHtml(a.original_name)}</span>
      <button type="button" data-idx="${idx}">×</button>
    </div>
  `).join("");
  bar.querySelectorAll("button").forEach((b) => {
    b.addEventListener("click", () => {
      state.pendingAttachmentsByRoom[room].splice(Number(b.dataset.idx), 1);
      renderPendingAttachments();
    });
  });
}

document.getElementById("btn-attach")?.addEventListener("click", () => {
  document.getElementById("file-input")?.click();
});

document.getElementById("file-input").addEventListener("change", async (e) => {
  const files = Array.from(e.target.files || []);
  const room = currentChatRoom();
  for (const f of files) {
    const fd = new FormData();
    fd.append("file", f);
    try {
      const r = await api("/api/upload", { method: "POST", body: fd });
      state.pendingAttachmentsByRoom[room].push(r.attachment);
      renderPendingAttachments();
    } catch (err) {
      alert(err.message);
    }
  }
  e.target.value = "";
});

document.getElementById("btn-at-soul").addEventListener("click", () => {
  const inp = document.getElementById("msg-input");
  inp.value = `@${state.soul.name} ` + inp.value;
  state.drafts[currentChatRoom()] = inp.value;
  inp.focus();
});

const msgInput = document.getElementById("msg-input");
msgInput.addEventListener("input", () => {
  if (state.activeView === "dm" || state.activeView === "group") {
    state.drafts[state.activeView] = msgInput.value;
  }
});
msgInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && window.innerWidth > 720) {
    e.preventDefault();
    document.getElementById("composer").requestSubmit();
  }
});

let composerSending = false;
document.getElementById("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (composerSending) return;
  const room = currentChatRoom();
  const content = msgInput.value.trim();
  const atts = [...(state.pendingAttachmentsByRoom[room] || [])];
  if (!content && !atts.length) return;

  composerSending = true;
  const sendBtn = document.getElementById("btn-send");
  if (sendBtn) sendBtn.disabled = true;
  msgInput.value = "";
  state.drafts[room] = "";
  state.pendingAttachmentsByRoom[room] = [];
  renderPendingAttachments();

  try {
    await api("/api/messages", {
      method: "POST",
      body: {
        room_type: room,
        content,
        attachments: atts,
      },
    });
  } catch (err) {
    msgInput.value = content;
    state.drafts[room] = content;
    state.pendingAttachmentsByRoom[room] = atts;
    renderPendingAttachments();
    alert(err.message);
  } finally {
    composerSending = false;
    if (sendBtn) sendBtn.disabled = false;
  }
});

// --- WebSocket Real-Time Stream & Auto-Resync ---
let typingTimer = null;
let hasConnectedOnce = false;

async function syncLatestMessages() {
  if (!state.me) return;
  try {
    const boot = await api("/api/bootstrap");
    state.soul = boot.soul || state.soul;
    const prevDmLen = state.dmMessages.length;
    const prevGrpLen = state.groupMessages.length;
    state.dmMessages = boot.dm_messages || [];
    state.groupMessages = boot.group_messages || [];
    state.moments = boot.moments || [];
    state.announcements = boot.announcements || [];
    state.myFeedbacks = boot.my_feedbacks || [];
    updateSoulChrome();
    if (
      (state.activeView === "dm" && state.dmMessages.length !== prevDmLen) ||
      (state.activeView === "group" && state.groupMessages.length !== prevGrpLen) ||
      state.activeView === "announcements" ||
      state.activeView === "feedback" ||
      state.activeView === "moments"
    ) {
      document.getElementById("typing-indicator").classList.add("hidden");
      renderStage();
    }
  } catch (_) {}
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && state.me) {
    syncLatestMessages();
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      connectWebSocket();
    }
  }
});

function connectWebSocket() {
  if (state.ws) {
    try { state.ws.close(); } catch (_) {}
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws`);
  state.ws = ws;

  ws.onopen = () => {
    if (hasConnectedOnce) {
      syncLatestMessages();
    }
    hasConnectedOnce = true;
  };

  ws.onmessage = (ev) => {
    const data = JSON.parse(ev.data || "{}");
    if (data.type === "soul_typing") {
      if (data.room_type === state.activeView) {
        const ind = document.getElementById("typing-indicator");
        ind.textContent = data.status_text || `${data.soul_name || state.soul.name} 正在输入…`;
        ind.classList.remove("hidden");
        clearTimeout(typingTimer);
        typingTimer = setTimeout(() => ind.classList.add("hidden"), data.ttl_ms || 6000);
      }
    } else if (data.type === "new_message") {
      document.getElementById("typing-indicator").classList.add("hidden");
      const m = data.message;
      const arr = m.room_type === "dm" ? state.dmMessages : state.groupMessages;
      if (!arr.some((x) => x.id === m.id)) {
        arr.push(m);
      }
      if (m.room_type === state.activeView) {
        const list = document.getElementById("messages-list");
        const notice = list.querySelector(".sys-notice");
        if (notice && arr.length === 1) notice.remove();
        list.appendChild(renderMessageElement(m));
        list.scrollTop = list.scrollHeight;
      } else if (m.sender_type === "soul" || m.sender_user_id !== state.me.id) {
        document.getElementById(m.room_type === "dm" ? "badge-dm" : "badge-group").classList.remove("hidden");
      }
      // Native Desktop (Electron) / Mobile (Capacitor) local push bridge when window unfocused or in another tab
      if ((m.sender_type === "soul" || m.sender_user_id !== state.me.id) && (document.hidden || m.room_type !== state.activeView)) {
        notifyNativeClient(
          m.room_type === "dm" ? `💬 ${m.sender_name}` : `🛋️ 小客厅 · ${m.sender_name}`,
          m.content || "[媒体消息]",
          m.room_type
        );
      }
    } else if (data.type === "message_meta_update") {
      const arr = data.room_type === "dm" ? state.dmMessages : state.groupMessages;
      const target = arr.find((x) => x.id === data.message_id);
      if (target) target.link_meta = data.link_meta;
      if (data.room_type === state.activeView) renderStage();
    } else if (data.type === "soul_status") {
      state.soul.name = data.name || state.soul.name;
      state.soul.mood = data.mood || state.soul.mood;
      state.soul.activity_status = data.activity_status || state.soul.activity_status;
      updateSoulChrome();
    } else if (data.type === "system_notice") {
      if (data.room_type === state.activeView) {
        const list = document.getElementById("messages-list");
        const div = document.createElement("div");
        div.className = "sys-notice";
        div.textContent = data.notice;
        list.appendChild(div);
        list.scrollTop = list.scrollHeight;
      }
    } else if (data.type === "moment_update") {
      const target = state.moments.find((x) => x.id === data.moment_id);
      if (target) {
        if (data.likes) target.likes = data.likes;
        if (data.comments) target.comments = data.comments;
        if (state.activeView === "moments") updateSingleMomentCard(data.moment_id);
      }
    } else if (data.type === "announcement_new") {
      const a = data.announcement;
      if (a && !state.announcements.some((x) => x.id === a.id)) {
        state.announcements.unshift(a);
        state.announcements.sort((x, y) => Number(y.pinned) - Number(x.pinned) || y.id - x.id);
      }
      if (state.activeView === "announcements") renderAnnouncements();
      else document.getElementById("badge-ann").classList.remove("hidden");
      if (a) notifyNativeClient(`📢 新公告：${a.title}`, a.content || "", "announcements");
    } else if (data.type === "announcement_refresh") {
      syncLatestMessages();
    } else if (data.type === "feedback_replied") {
      const fb = state.myFeedbacks.find((x) => x.id === data.feedback_id);
      if (fb) {
        fb.status = data.status;
        fb.owner_reply = data.owner_reply;
        fb.replied_at = data.replied_at;
      }
      if (state.activeView === "feedback") renderFeedbacks();
      else document.getElementById("badge-fb").classList.remove("hidden");
    }
  };

  ws.onclose = () => {
    setTimeout(() => {
      if (state.me) connectWebSocket();
    }, 3000);
  };
}

setInterval(() => {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send("ping");
  }
}, 25000);

// --- Native App Bridge (Electron / Capacitor) & VAPID Web Push ---
function notifyNativeClient(title, body, targetView) {
  try {
    if (window.DLNativeBridge && typeof window.DLNativeBridge.notify === "function") {
      window.DLNativeBridge.notify({ title, body: (body || "").slice(0, 140), view: targetView || "dm" });
      return;
    }
    if (window.Capacitor?.Plugins?.LocalNotifications) {
      window.Capacitor.Plugins.LocalNotifications.schedule({
        notifications: [{
          id: Math.floor(Date.now() % 2147483647),
          title,
          body: (body || "").slice(0, 140),
          extra: { view: targetView || "dm" },
        }],
      }).catch(() => {});
    }
  } catch (_) {}
}

window.addEventListener("dl-open-view", (ev) => {
  const v = ev.detail?.view;
  if (v && ["dm", "group", "moments", "announcements", "feedback"].includes(v)) {
    switchActiveView(v, { syncUrl: true });
  }
});

function _urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; ++i) out[i] = raw.charCodeAt(i);
  return out;
}

async function refreshPushButtonState() {
  const btn = document.getElementById("btn-push-toggle");
  if (!btn) return;
  if (window.DLNativeBridge || window.Capacitor) {
    btn.textContent = "🔔 原生通知已就绪";
    btn.style.color = "var(--ok)";
    return;
  }
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    btn.textContent = "🔕 当前环境不支持推送";
    btn.disabled = true;
    return;
  }
  try {
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.getSubscription();
    if (sub) {
      btn.textContent = "🔔 推送已开启";
      btn.style.color = "var(--ok)";
    } else {
      btn.textContent = "🔔 开启通知";
      btn.style.color = "";
    }
  } catch (_) {}
}

document.getElementById("btn-push-toggle")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-push-toggle");
  if (window.DLNativeBridge) {
    window.DLNativeBridge.notify({ title: "🔔 小飞鱼桌面通知测试", body: "桌面端原生推送已就绪！", view: "dm" });
    return;
  }
  if (window.Capacitor?.Plugins?.LocalNotifications) {
    await window.Capacitor.Plugins.LocalNotifications.requestPermissions();
    notifyNativeClient("🔔 小飞鱼手机通知测试", "移动端原生推送已就绪！", "dm");
    return;
  }
  if (!("Notification" in window) || !("serviceWorker" in navigator)) {
    alert("当前浏览器不支持 Web Push（iPhone 请先点击底部分享 -> 添加到主屏幕后再打开）");
    return;
  }
  const perm = await Notification.requestPermission();
  if (perm !== "granted") {
    alert("未获得系统通知权限，请在系统设置中允许通知。");
    return;
  }
  try {
    const reg = await navigator.serviceWorker.ready;
    const existing = await reg.pushManager.getSubscription();
    if (existing) {
      await api("/api/push/test", { method: "POST" });
      btn.textContent = "🔔 已发测试通知 ✓";
      setTimeout(refreshPushButtonState, 2000);
      return;
    }
    const { public_key } = await api("/api/push/vapid-key");
    const sub = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: _urlBase64ToUint8Array(public_key),
    });
    const subJson = sub.toJSON();
    await api("/api/push/subscribe", {
      method: "POST",
      body: {
        endpoint: subJson.endpoint,
        keys: subJson.keys,
        device_label: navigator.userAgent.slice(0, 50),
      },
    });
    await api("/api/push/test", { method: "POST" });
    await refreshPushButtonState();
  } catch (err) {
    alert("开启推送失败：" + err.message);
  }
});

async function initApp() {
  try {
    const boot = await api("/api/bootstrap");
    state.me = boot.me;
    state.soul = boot.soul;
    state.members = {};
    (boot.members || []).forEach((m) => (state.members[m.id] = m));
    state.dmMessages = boot.dm_messages || [];
    state.groupMessages = boot.group_messages || [];
    state.moments = boot.moments || [];
    state.announcements = boot.announcements || [];
    state.myFeedbacks = boot.my_feedbacks || [];

    const urlView = new URLSearchParams(location.search).get("view");
    if (urlView && ["dm", "group", "moments", "announcements", "feedback"].includes(urlView)) {
      state.activeView = urlView;
      document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === urlView));
    }

    document.getElementById("me-chip").textContent = `👤 ${state.me.display_name}`;
    document.getElementById("auth-view").classList.add("hidden");
    document.getElementById("app-view").classList.remove("hidden");
    renderStage();
    connectWebSocket();
    refreshPushButtonState();
  } catch (_) {
    document.getElementById("auth-view").classList.remove("hidden");
    document.getElementById("app-view").classList.add("hidden");
  }
}

// --- In-App Fullscreen Image Lightbox & Back-Button Handling ---
function isImageLightboxOpen() {
  const lb = document.getElementById("img-lightbox");
  return Boolean(lb && !lb.classList.contains("hidden"));
}

function openImageLightbox(url) {
  const lb = document.getElementById("img-lightbox");
  const img = document.getElementById("lightbox-img");
  if (!lb || !img || !url) return;
  img.src = url;
  lb.classList.remove("hidden");
  // On regular mobile browsers (non-Capacitor), push lightweight state so hardware Back closes lightbox
  if (!window.Capacitor) {
    try {
      history.pushState({ dlLightbox: true }, "");
    } catch (_) {}
  }
}

function closeImageLightbox(fromPopState = false) {
  const lb = document.getElementById("img-lightbox");
  const img = document.getElementById("lightbox-img");
  if (!lb || lb.classList.contains("hidden")) return false;
  lb.classList.add("hidden");
  if (img) img.src = "";
  if (!fromPopState && !window.Capacitor && history.state && history.state.dlLightbox) {
    try {
      history.back();
    } catch (_) {}
  }
  return true;
}

window.__dlIsLightboxOpen = isImageLightboxOpen;
window.__dlCloseLightbox = () => closeImageLightbox(true);

document.addEventListener("click", (e) => {
  const target = e.target;
  if (target && target.classList && target.classList.contains("zoomable-img")) {
    e.preventDefault();
    openImageLightbox(target.dataset.fullSrc || target.src);
    return;
  }
  if (target && (target.id === "img-lightbox" || target.id === "lightbox-close")) {
    closeImageLightbox(false);
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && isImageLightboxOpen()) {
    closeImageLightbox(false);
  }
});

window.addEventListener("popstate", (ev) => {
  if (isImageLightboxOpen()) {
    closeImageLightbox(true);
    return;
  }
  const v = ev.state?.view || new URLSearchParams(location.search).get("view") || "dm";
  if (state.me && ["dm", "group", "moments", "announcements", "feedback"].includes(v) && v !== state.activeView) {
    switchActiveView(v, { syncUrl: false });
  }
});

window.addEventListener("pageshow", (e) => {
  if (e.persisted && !state.me) {
    initApp();
  }
});

if (window.Capacitor?.Plugins?.App?.addListener) {
  window.Capacitor.Plugins.App.addListener("backButton", () => {
    if (isImageLightboxOpen()) {
      closeImageLightbox(true);
      return;
    }
    window.Capacitor.Plugins.App.exitApp();
  });
}

initApp();
