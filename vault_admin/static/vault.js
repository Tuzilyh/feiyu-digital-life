const api = async (path, opts = {}) => {
  const headers = Object.assign({ "X-Vault-Request": "1" }, opts.headers || {});
  if (opts.body && typeof opts.body === "object") {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path.replace(/^\//, ""), Object.assign({}, opts, { headers }));
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `请求失败 (${res.status})`);
  }
  return data;
};

const esc = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const TRAIT_LABELS = {
  curiosity: "好奇探索 (Curiosity)",
  autonomy: "独立主见 (Autonomy)",
  extraversion: "社交外向 (Extraversion)",
  warmth: "共情温度 (Warmth)",
  playfulness: "幽默毒舌 (Playfulness)",
};

let dashData = null;

async function checkSession() {
  try {
    const st = await api("api/auth/status");
    if (st.totp_enabled) {
      document.getElementById("totp-group").classList.remove("hidden");
    }
    if (st.authenticated) {
      document.getElementById("auth-screen").classList.add("hidden");
      document.getElementById("dashboard-screen").classList.remove("hidden");
      await loadDashboard(st.totp_enabled);
    }
  } catch (e) {
    console.error(e);
  }
}

document.getElementById("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errEl = document.getElementById("login-error");
  errEl.classList.add("hidden");
  try {
    await api("api/auth/login", {
      method: "POST",
      body: {
        password: document.getElementById("login-password").value,
        totp_code: document.getElementById("login-totp").value,
      },
    });
    document.getElementById("login-password").value = "";
    document.getElementById("auth-screen").classList.add("hidden");
    document.getElementById("dashboard-screen").classList.remove("hidden");
    const st = await api("api/auth/status");
    await loadDashboard(st.totp_enabled);
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
});

document.getElementById("btn-logout").addEventListener("click", async () => {
  await api("api/auth/logout", { method: "POST" }).catch(() => {});
  location.reload();
});

document.getElementById("btn-refresh").addEventListener("click", () => loadDashboard());

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(btn.dataset.tab).classList.add("active");
  });
});

function renderSecretRows(containerId, groupName) {
  const wrap = document.getElementById(containerId);
  wrap.innerHTML = "";
  const items = dashData.secret_schema.filter((s) => s.group === groupName);
  items.forEach((item) => {
    const st = dashData.secrets_status[item.key] || {};
    const div = document.createElement("div");
    div.className = "secret-row";
    div.innerHTML = `
      <div class="secret-head">
        <span>${item.label}</span>
        <span class="${st.configured ? "badge-set" : "badge-unset"}">
          ${st.configured ? "已加密配置: " + st.masked : "未配置"}
        </span>
      </div>
      <div class="secret-controls">
        <input type="password" data-secret-key="${item.key}" placeholder="${st.configured ? "留空保持不变，输入新值则覆盖" : item.placeholder}" autocomplete="new-password" />
        ${st.configured ? `<button type="button" class="btn-danger-ghost btn-clear-secret" data-key="${item.key}">清空</button>` : ""}
      </div>
    `;
    wrap.appendChild(div);
  });

  wrap.querySelectorAll(".btn-clear-secret").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!confirm(`确定要清空 ${btn.dataset.key} 吗？`)) return;
      await api("api/secrets", { method: "POST", body: { secrets: { [btn.dataset.key]: "__CLEAR__" } } });
      await loadDashboard();
    });
  });
}

async function loadDashboard(totpEnabledFlag) {
  dashData = await api("api/dashboard");
  const soul = dashData.soul;
  document.getElementById("soul-header-meta").textContent =
    `个体：${soul.name} · 当前状态：${soul.activity_status} · 心情：${soul.current_mood?.label || "平静"}`;

  renderSecretRows("models-secrets-list", "models");
  renderSecretRows("telegram-secrets-list", "telegram");
  renderSecretRows("platforms-secrets-list", "platforms");

  // Settings
  const settingKeys = [
    "primary_chat_provider",
    "openai_base_url",
    "openai_chat_model",
    "openai_deep_model",
    "gemini_chat_model",
    "gemini_multimodal_model",
    "gemini_fast_model",
    "gemini_deep_model",
    "gemini_image_model",
    "gemini_video_model",
  ];
  settingKeys.forEach((k) => {
    const el = document.getElementById("set-" + k);
    if (el && dashData.settings[k] !== undefined) el.value = dashData.settings[k];
  });

  // Lifecycle settings population
  const lcKeys = [
    "no_surf_start",
    "no_surf_end",
    "silent_start",
    "silent_end",
    "summary_time",
    "heartbeat_interval_minutes",
    "surf_probability",
    "surf_max_items",
    "proactive_cooldown_hours",
    "proactive_probability",
    "thought_moment_probability",
    "daily_image_auto_limit",
    "daily_video_auto_limit",
    "daily_external_comment_limit",
    "max_users",
  ];
  lcKeys.forEach((k) => {
    const el = document.getElementById("lc-" + k);
    if (el && dashData.settings[k] !== undefined) el.value = dashData.settings[k];
  });
  const lcPill = document.getElementById("lc-phase-pill");
  if (lcPill && dashData.lifecycle_phase) {
    lcPill.textContent = dashData.lifecycle_phase;
  }

  // Invites
  const invWrap = document.getElementById("invites-table-wrap");
  invWrap.innerHTML = `
    <table>
      <thead><tr><th>邀请码 (点击复制)</th><th>角色</th><th>备注</th><th>状态</th><th>操作</th></tr></thead>
      <tbody>
        ${dashData.invites.map((iv) => `
          <tr>
            <td><code class="copyable" style="cursor:pointer" data-copy="${iv.code}">${iv.code}</code></td>
            <td>${iv.role === "origin_bond" ? "🌟 初始羁绊 (3.0x)" : "友人 (1.0x)"}</td>
            <td>${iv.note || "-"}</td>
            <td>${iv.used_by ? `已由 <strong>${iv.used_by_name}</strong> 使用` : '<span style="color:var(--ok)">未使用</span>'}</td>
            <td>${!iv.used_by ? `<button class="btn-danger-ghost btn-del-inv" data-code="${iv.code}" style="padding:4px 10px;font-size:12px;">删除</button>` : "-"}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
  invWrap.querySelectorAll(".copyable").forEach((el) => {
    el.addEventListener("click", () => {
      navigator.clipboard.writeText(el.dataset.copy);
      const orig = el.textContent;
      el.textContent = "已复制 ✓";
      setTimeout(() => (el.textContent = orig), 1200);
    });
  });
  invWrap.querySelectorAll(".btn-del-inv").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`api/invites/${encodeURIComponent(btn.dataset.code)}`, { method: "DELETE" });
      await loadDashboard();
    });
  });

  // Users
  const uWrap = document.getElementById("users-table-wrap");
  if (!dashData.users.length) {
    uWrap.innerHTML = `<p class="hint">暂无注册成员。请复制上方初始羁绊邀请码前往 PWA 注册你的账号。</p>`;
  } else {
    uWrap.innerHTML = `
      <table>
        <thead><tr><th>ID</th><th>用户名 / 昵称</th><th>羁绊身份</th><th>性格影响权重</th><th>信任度</th><th>操作</th></tr></thead>
        <tbody>
          ${dashData.users.map((u) => `
            <tr>
              <td>#${u.id}</td>
              <td><strong>${u.display_name}</strong> <small style="color:var(--muted)">(@${u.username})</small></td>
              <td><input type="checkbox" id="ob-${u.id}" ${u.is_origin_bond ? "checked" : ""} style="width:auto" /> 初始羁绊</td>
              <td><input type="number" step="0.5" min="0.1" max="10" id="uw-${u.id}" value="${u.influence_weight}" style="width:90px" /></td>
              <td>${Number(u.trust_level).toFixed(2)}</td>
              <td><button class="btn-secondary btn-save-u" data-uid="${u.id}" style="padding:5px 12px;font-size:12px;">保存</button></td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    `;
    uWrap.querySelectorAll(".btn-save-u").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const uid = btn.dataset.uid;
        await api(`api/users/${uid}/weight`, {
          method: "POST",
          body: {
            influence_weight: parseFloat(document.getElementById(`uw-${uid}`).value || "1.0"),
            is_origin_bond: document.getElementById(`ob-${uid}`).checked,
          },
        });
        btn.textContent = "已保存 ✓";
        setTimeout(() => (btn.textContent = "保存"), 1200);
      });
    });
  }

  // Soul Seed
  document.getElementById("soul-name").value = soul.name || "阿澈";
  document.getElementById("soul-identity").value = soul.persona_seed?.core_identity || "";
  document.getElementById("soul-wake-start").value = soul.persona_seed?.daily_rhythm?.wake_start || "09:00";
  document.getElementById("soul-wake-end").value = soul.persona_seed?.daily_rhythm?.wake_end || "01:30";

  const slidersWrap = document.getElementById("soul-traits-sliders");
  slidersWrap.innerHTML = "";
  Object.entries(TRAIT_LABELS).forEach(([k, label]) => {
    const val = soul.traits?.[k] ?? 0.6;
    const box = document.createElement("div");
    box.className = "trait-box";
    box.innerHTML = `
      <div style="display:flex;justify-content:space-between;font-size:13px;">
        <span>${label}</span>
        <strong id="lbl-trait-${k}">${Number(val).toFixed(2)}</strong>
      </div>
      <input type="range" min="0.1" max="0.95" step="0.01" value="${val}" data-trait="${k}" />
    `;
    box.querySelector("input").addEventListener("input", (ev) => {
      document.getElementById(`lbl-trait-${k}`).textContent = Number(ev.target.value).toFixed(2);
    });
    slidersWrap.appendChild(box);
  });

  // Memory & Taste stats
  const memWrap = document.getElementById("memory-stats-badges");
  const memEntries = Object.entries(dashData.memory_stats || {});
  memWrap.innerHTML = memEntries.length
    ? memEntries.map(([sc, cnt]) => `<span class="pill">记忆舱 <code>${sc}</code>: <strong>${cnt}</strong> 条</span>`).join("")
    : `<span class="hint">各隔离记忆舱当前为空，开始聊天后将自动沉淀记忆。</span>`;

  const tasteWrap = document.getElementById("taste-tags-cloud");
  const tastes = Object.entries(soul.taste_graph || {});
  tasteWrap.innerHTML = tastes.length
    ? tastes.map(([tag, score]) => `<span class="pill">🎵 ${tag} (${Number(score).toFixed(2)})</span>`).join("")
    : `<span class="hint">审美图谱当前留白，等待冲浪与分享唤醒它的第一份喜好。</span>`;

  // Inner thoughts
  const tf = document.getElementById("thoughts-feed");
  tf.innerHTML = (dashData.recent_thoughts || []).length
    ? dashData.recent_thoughts.map((t) => `
        <div class="thought-item">
          <div class="meta">[${t.room_type === "dm" ? "私聊" : "群聊"}] ${new Date(t.created_at).toLocaleString()}</div>
          <div class="os">💭 潜意识 OS：${t.inner_thought}</div>
          <div>💬 实际开口：${t.content}</div>
        </div>
      `).join("")
    : `<p class="hint">暂无对话记录。</p>`;

  // Approvals Queue Split: (1) Comments (Human Review) vs (2) Creations (Auto-Audit + Over-Quota Human Review)
  const apprs = dashData.pending_approvals || [];
  const pendCnt = apprs.filter((a) => a.status === "pending").length;
  const apprBadge = document.getElementById("appr-open-badge");
  if (pendCnt > 0) {
    apprBadge.textContent = pendCnt;
    apprBadge.classList.remove("hidden");
  } else {
    apprBadge.classList.add("hidden");
  }

  const dq = dashData.daily_creation_quota || { image_used: 0, image_limit: 5, video_used: 0, video_limit: 1 };
  const qPill = document.getElementById("creation-quota-pill");
  if (qPill) {
    qPill.textContent = `今日已生成：🖼️ 图片 ${dq.image_used}/${dq.image_limit} 张 · 🎬 视频 ${dq.video_used}/${dq.video_limit} 条`;
  }

  const statusBadge = (st) => {
    if (st === "pending") return '<span style="color:var(--warn)">● 待你人工审阅</span>';
    if (st === "auto_approved") return '<span style="color:var(--ok)">🤖 合规自动放行</span>';
    if (st === "auto_rejected") return '<span style="color:var(--danger)">🛡️ 合规静默拦截</span>';
    if (st === "approved_internal") return '<span style="color:#7dd3fc">🏠 已内部发表 (/comment)</span>';
    if (st === "approved") return '<span style="color:var(--ok)">✓ 人工批准执行</span>';
    return '<span style="color:var(--muted)">已静默内化放弃</span>';
  };

  const renderApprovalCards = (wrapId, list, emptyMsg) => {
    const wrap = document.getElementById(wrapId);
    if (!wrap) return;
    if (!list.length) {
      wrap.innerHTML = `<p class="hint">${emptyMsg}</p>`;
      return;
    }
    wrap.innerHTML = list.map((a) => {
      const isComment = a.action_type === "comment";
      const isPending = a.status === "pending";
      const titleTag = isComment
        ? `💬 拟发评论 [${esc(a.platform)}]`
        : `🎨 自主${a.platform === "video" ? "短视频" : "插画"}创作 (预估 ~$${Number(a.estimated_cost_usd || 0).toFixed(2)})`;
      const borderCol = isPending
        ? "var(--warn)"
        : ((a.status === "approved" || a.status === "auto_approved")
            ? "var(--ok)"
            : (a.status === "approved_internal"
                ? "#38bdf8"
                : (a.status === "auto_rejected" ? "var(--danger)" : "var(--border)")));
      return `
        <div class="thought-item" style="border-left-color:${borderCol}">
          <div class="meta" style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;">
            <span><strong>${titleTag}</strong> · ${new Date(a.created_at).toLocaleString()}</span>
            <span>${statusBadge(a.status)}</span>
          </div>
          ${a.target_url ? `<div style="font-size:12.5px;margin-bottom:4px;">来源链接：<a href="${esc(a.target_url)}" target="_blank" style="color:var(--accent)">${esc(a.target_url)}</a></div>` : ""}
          <div class="os">💭 触发内心 OS：${esc(a.inner_reason)}</div>
          ${a.review_note ? `<div style="font-size:12px;color:#9ec1ff;margin:4px 0;">📋 审核备注：${esc(a.review_note)}</div>` : ""}
          ${isPending ? `
            <textarea id="appr-edit-${a.id}" rows="2" style="margin:6px 0;">${esc(a.draft_content)}</textarea>
            <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:6px;">
              <button type="button" class="btn-primary btn-appr-ok" data-id="${a.id}" style="padding:7px 14px;font-size:12.5px;">
                ${isComment ? "✅ 批准并发布评论" : "🎨 批准并立即生成作品"}
              </button>
              ${isComment ? `
              <button type="button" class="btn-secondary btn-appr-internal" data-id="${a.id}" style="padding:7px 14px;font-size:12.5px;border-color:rgba(56,189,248,0.5);color:#bae6fd;" title="仅发表到 /comment 网页，不发送到外部平台，对本体而言与正常发布无异">
                🏠 内部发表
              </button>
              ` : ""}
              <input type="text" id="appr-note-${a.id}" placeholder="若驳回，可选填一句潜意识念头（如：评论区在吵架别掺和）" style="flex:1;min-width:200px;" />
              <button type="button" class="btn-danger-ghost btn-appr-no" data-id="${a.id}" style="padding:7px 14px;font-size:12.5px;">
                ${isComment ? "🚫 算了不发" : "💤 攒着下次"}
              </button>
            </div>
            <div id="appr-res-${a.id}" style="font-size:12.5px;margin-top:6px;color:var(--muted);"></div>
          ` : `
            <div style="white-space:pre-wrap;font-size:13.5px;margin-top:4px;">内容：${esc(a.draft_content)}</div>
          `}
        </div>
      `;
    }).join("");

    wrap.querySelectorAll(".btn-appr-ok").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        const resEl = document.getElementById(`appr-res-${id}`);
        btn.disabled = true;
        resEl.style.color = "var(--accent)";
        resEl.textContent = "正在执行中（如为生图/生视频约需 15~60 秒），请稍候…";
        try {
          const r = await api(`api/approvals/${id}/resolve`, {
            method: "POST",
            body: {
              approve: true,
              internal_only: false,
              edited_content: document.getElementById(`appr-edit-${id}`).value,
            },
          });
          resEl.style.color = r.ok ? "var(--ok)" : "var(--danger)";
          resEl.textContent = r.detail;
          if (r.ok) setTimeout(() => loadDashboard(), 1500);
          else btn.disabled = false;
        } catch (err) {
          resEl.style.color = "var(--danger)";
          resEl.textContent = err.message;
          btn.disabled = false;
        }
      });
    });

    wrap.querySelectorAll(".btn-appr-internal").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        const resEl = document.getElementById(`appr-res-${id}`);
        btn.disabled = true;
        resEl.style.color = "#7dd3fc";
        resEl.textContent = "正在内部发表至 /comment…";
        try {
          const r = await api(`api/approvals/${id}/resolve`, {
            method: "POST",
            body: {
              approve: true,
              internal_only: true,
              edited_content: document.getElementById(`appr-edit-${id}`).value,
            },
          });
          resEl.style.color = r.ok ? "#7dd3fc" : "var(--danger)";
          resEl.textContent = r.detail;
          if (r.ok) setTimeout(() => loadDashboard(), 1200);
          else btn.disabled = false;
        } catch (err) {
          resEl.style.color = "var(--danger)";
          resEl.textContent = err.message;
          btn.disabled = false;
        }
      });
    });

    wrap.querySelectorAll(".btn-appr-no").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        const note = document.getElementById(`appr-note-${id}`).value;
        await api(`api/approvals/${id}/resolve`, {
          method: "POST",
          body: { approve: false, subconscious_note: note },
        });
        await loadDashboard();
      });
    });
  };

  renderApprovalCards(
    "vault-comment-approvals",
    apprs.filter((a) => a.action_type === "comment"),
    "暂无待审或历史评论草稿。"
  );
  renderApprovalCards(
    "vault-creation-approvals",
    apprs.filter((a) => a.action_type === "creation"),
    "暂无自动或待审的插画/视频生成记录。"
  );

  // Billing & Token Usage Dashboard
  const us = dashData.usage_summary;
  if (us) {
    const fmtUsd = (v) => `$${Number(v || 0).toFixed(4)}`;
    const fmtTok = (n) => {
      const v = Number(n || 0);
      if (v >= 1000000) return (v / 1000000).toFixed(2) + "M";
      if (v >= 1000) return (v / 1000).toFixed(1) + "K";
      return String(v);
    };
    const tToday = us.today || {};
    const tMonth = us.month || {};
    const todayTotalTok = (tToday.input_tokens || 0) + (tToday.output_tokens || 0) + (tToday.thought_tokens || 0);
    const monthTotalTok = (tMonth.input_tokens || 0) + (tMonth.output_tokens || 0) + (tMonth.thought_tokens || 0);
    const cacheRate = tMonth.input_tokens > 0 ? ((tMonth.cached_tokens / tMonth.input_tokens) * 100).toFixed(1) : "0.0";

    document.getElementById("billing-kpi-grid").innerHTML = `
      <div class="trait-box">
        <div style="font-size:12px;color:var(--muted);">今日预估花费 (USD)</div>
        <div style="font-size:24px;font-weight:700;color:var(--ok);margin:4px 0;">${fmtUsd(tToday.cost_usd)}</div>
        <div style="font-size:12px;color:var(--muted);">调用 ${tToday.calls || 0} 次 · Token ${fmtTok(todayTotalTok)}</div>
      </div>
      <div class="trait-box">
        <div style="font-size:12px;color:var(--muted);">本月累计花费 (USD)</div>
        <div style="font-size:24px;font-weight:700;color:#9ec1ff;margin:4px 0;">${fmtUsd(tMonth.cost_usd)}</div>
        <div style="font-size:12px;color:var(--muted);">调用 ${tMonth.calls || 0} 次 · Token ${fmtTok(monthTotalTok)}</div>
      </div>
      <div class="trait-box">
        <div style="font-size:12px;color:var(--muted);">按日均推算 30 天预测</div>
        <div style="font-size:24px;font-weight:700;color:var(--warn);margin:4px 0;">$${Number(tMonth.projected_30d_usd || 0).toFixed(2)}</div>
        <div style="font-size:12px;color:var(--muted);">已统计 ${tMonth.active_days || 0} 个活跃日</div>
      </div>
      <div class="trait-box">
        <div style="font-size:12px;color:var(--muted);">本月隐式缓存命中率</div>
        <div style="font-size:24px;font-weight:700;color:var(--text);margin:4px 0;">${cacheRate}%</div>
        <div style="font-size:12px;color:var(--muted);">命中缓存 ${fmtTok(tMonth.cached_tokens)} Token</div>
      </div>
    `;

    const sceneNames = {
      chat: "💬 日常私聊 / 群聊",
      multimodal: "👁️ 多模态看图 / 视频 / 听歌",
      surf: "🌊 后台多平台自主冲浪",
      group_gate: "👂 群聊读空气预判",
      moment_reply: "✨ 动态墙评论回复",
      proactive: "👋 主动找人搭话",
      thought_moment: "✍️ 随手纯文字动态",
      dream: "🌙 05:30 总结脱敏与日记",
      safety_audit: "🛡️ 创作合规自动审查",
      image_gen: "🎨 自主插画生成",
      video_gen: "🎬 自主短视频生成",
      embedding: "🧠 向量记忆嵌入",
    };

    const renderBreakdown = (elId, rows, labelFn, emptyTxt) => {
      const el = document.getElementById(elId);
      if (!rows || !rows.length) {
        el.innerHTML = `<p class="hint">${emptyTxt}</p>`;
        return;
      }
      el.innerHTML = `
        <table>
          <thead><tr><th>项目</th><th>调用次数</th><th>输入 / 缓存 Token</th><th>输出(含思考) Token</th><th>预估费用 (USD)</th></tr></thead>
          <tbody>
            ${rows.map((r) => `
              <tr>
                <td><strong>${esc(labelFn(r))}</strong></td>
                <td>${r.calls}</td>
                <td>${fmtTok(r.input_tokens)} <small style="color:var(--ok)">(缓存 ${fmtTok(r.cached_tokens)})</small></td>
                <td>${fmtTok(r.output_tokens)}</td>
                <td style="color:var(--ok);font-family:monospace;">${fmtUsd(r.cost_usd)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      `;
    };

    renderBreakdown("billing-scene-table", us.by_scene, (r) => sceneNames[r.scene] || r.scene, "本月暂无记账记录，开始对话或冲浪后将实时显示。");
    renderBreakdown("billing-model-table", us.by_model, (r) => r.model, "本月暂无模型消耗记录。");

    const dRows = us.daily_14d || [];
    const maxDayCost = Math.max(0.0001, ...dRows.map((d) => Number(d.cost_usd || 0)));
    const dailyEl = document.getElementById("billing-daily-table");
    dailyEl.innerHTML = dRows.length
      ? `<table>
          <thead><tr><th>日期 (北京时间)</th><th>调用次数</th><th>输入 / 输出 Token</th><th>单日趋势</th><th>单日账单 (USD)</th></tr></thead>
          <tbody>
            ${dRows.map((d) => {
              const pct = Math.min(100, Math.round((Number(d.cost_usd || 0) / maxDayCost) * 100));
              return `
                <tr>
                  <td><code>${d.day}</code></td>
                  <td>${d.calls}</td>
                  <td>${fmtTok(d.input_tokens)} / ${fmtTok(d.output_tokens)}</td>
                  <td style="width:180px;">
                    <div style="background:var(--bg);border-radius:999px;height:8px;overflow:hidden;border:1px solid var(--border);">
                      <div style="background:var(--accent);height:100%;width:${pct}%;"></div>
                    </div>
                  </td>
                  <td style="color:var(--ok);font-family:monospace;">${fmtUsd(d.cost_usd)}</td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>`
      : `<p class="hint">近 14 天暂无单日账单记录。</p>`;
  }

  // Interest Subscriptions List
  const subsWrap = document.getElementById("vault-subs-list");
  if (subsWrap) {
    const subs = dashData.interest_subscriptions || [];
    subsWrap.innerHTML = subs.length
      ? `<table>
          <thead><tr><th>来源类型</th><th>名称</th><th>链接</th><th>喜欢次数 / 来源</th><th>操作</th></tr></thead>
          <tbody>
            ${subs.map((sb) => `
              <tr>
                <td><code>${esc(sb.source_type)}</code></td>
                <td><strong>${esc(sb.display_name)}</strong></td>
                <td style="font-size:12px;"><a href="${esc(sb.url)}" target="_blank" style="color:var(--accent)">${esc(sb.url.slice(0, 52))}</a></td>
                <td>❤️ ${sb.like_hits} · ${sb.auto_added ? "飞鱼自动关注" : "手动投喂"}</td>
                <td><button class="btn-danger-ghost btn-del-sub" data-id="${sb.id}" style="padding:3px 9px;font-size:12px;">移除</button></td>
              </tr>
            `).join("")}
          </tbody>
        </table>`
      : `<p class="hint">暂无兴趣订阅源，飞鱼后续冲浪遇到很喜欢的创作者会自动关注，或由你手动添加。</p>`;

    subsWrap.querySelectorAll(".btn-del-sub").forEach((b) => {
      b.addEventListener("click", async () => {
        await api(`api/subscriptions/${b.dataset.id}`, { method: "DELETE" });
        await loadDashboard();
      });
    });
  }

  // Surf History
  const shWrap = document.getElementById("vault-surf-history");
  const shList = dashData.surf_history || [];
  shWrap.innerHTML = shList.length
    ? shList.map((s) => `
        <div class="thought-item" style="border-left-color:${s.liked ? "var(--ok)" : "var(--border)"}">
          <div class="meta" style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;">
            <span><strong>[${esc(s.platform)}]</strong> <a href="${esc(s.url)}" target="_blank" style="color:var(--accent)">${esc(s.title)}</a></span>
            <span>${s.liked ? "❤️ 标记喜欢" : "👀 随便看看"} · 兴趣度 ${Number(s.interest_score || 0).toFixed(2)} ${s.drafted_comment ? "· 💬 起了评" : ""} · ${new Date(s.created_at).toLocaleString()}</span>
          </div>
          <div class="os">💭 ${esc(s.inner_thought)}</div>
        </div>
      `).join("")
    : `<p class="hint">暂无冲浪足迹。</p>`;

  // Announcements & Friend Feedbacks
  const anns = dashData.announcements || [];
  const annWrap = document.getElementById("vault-ann-list");
  annWrap.innerHTML = anns.length
    ? `<table>
        <thead><tr><th>状态</th><th>标题与内容</th><th>署名 / 时间</th><th>操作</th></tr></thead>
        <tbody>
          ${anns.map((a) => `
            <tr>
              <td>${a.pinned ? '<span style="color:var(--warn)">📌 置顶</span>' : '普通'}</td>
              <td><strong>${esc(a.title)}</strong><div style="color:var(--muted);font-size:12.5px;white-space:pre-wrap;margin-top:3px;">${esc(a.content)}</div></td>
              <td style="font-size:12px;color:var(--muted)">${esc(a.author_name)}<br/>${new Date(a.created_at).toLocaleString()}</td>
              <td style="white-space:nowrap;">
                <button class="btn-secondary btn-pin-ann" data-id="${a.id}" style="padding:4px 9px;font-size:12px;">${a.pinned ? "取消置顶" : "置顶"}</button>
                <button class="btn-danger-ghost btn-del-ann" data-id="${a.id}" style="padding:4px 9px;font-size:12px;">删除</button>
              </td>
            </tr>
          `).join("")}
        </tbody>
      </table>`
    : `<p class="hint">当前还没有发布过公告。</p>`;

  annWrap.querySelectorAll(".btn-pin-ann").forEach((b) => {
    b.addEventListener("click", async () => {
      await api(`api/announcements/${b.dataset.id}/pin`, { method: "POST" });
      await loadDashboard();
    });
  });
  annWrap.querySelectorAll(".btn-del-ann").forEach((b) => {
    b.addEventListener("click", async () => {
      if (!confirm("确定删除这条公告吗？")) return;
      await api(`api/announcements/${b.dataset.id}`, { method: "DELETE" });
      await loadDashboard();
    });
  });

  const fbs = dashData.feedbacks || [];
  const openCnt = fbs.filter((f) => f.status === "open").length;
  const badgeEl = document.getElementById("fb-open-badge");
  if (openCnt > 0) {
    badgeEl.textContent = openCnt;
    badgeEl.classList.remove("hidden");
  } else {
    badgeEl.classList.add("hidden");
  }

  const catMap = { suggestion: "💡 建议想法", bug: "🐛 问题反馈", note: "💬 留言悄悄话" };
  const statusMap = {
    open: '<span style="color:var(--warn)">● 待回复</span>',
    replied: '<span style="color:var(--ok)">✓ 已回复</span>',
    resolved: '<span style="color:var(--muted)">✓ 已完结</span>',
  };
  const fbWrap = document.getElementById("vault-fb-list");
  fbWrap.innerHTML = fbs.length
    ? fbs.map((f) => `
        <div class="thought-item" style="border-left-color:${f.status === "open" ? "var(--warn)" : "var(--ok)"}">
          <div class="meta" style="display:flex;justify-content:space-between;">
            <span><strong>${esc(f.user_name)}</strong> (@${esc(f.username || "-")}) · ${catMap[f.category] || esc(f.category)} · ${new Date(f.created_at).toLocaleString()}</span>
            <span>${statusMap[f.status] || esc(f.status)}</span>
          </div>
          <div style="white-space:pre-wrap;font-size:14px;margin:6px 0 10px;">${esc(f.content)}</div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <input type="text" id="fbrep-${f.id}" value="${esc(f.owner_reply || "")}" placeholder="输入给 ${esc(f.user_name)} 的回复…" style="flex:1;min-width:220px;" />
            <select id="fbst-${f.id}" style="width:auto;">
              <option value="replied" ${f.status === "replied" ? "selected" : ""}>标记为已回复</option>
              <option value="resolved" ${f.status === "resolved" ? "selected" : ""}>标记为已解决</option>
              <option value="open" ${f.status === "open" ? "selected" : ""}>保持待处理</option>
            </select>
            <button type="button" class="btn-primary btn-reply-fb" data-id="${f.id}" style="padding:7px 14px;font-size:12.5px;">发送回复</button>
          </div>
        </div>
      `).join("")
    : `<p class="hint">暂时还没有收到好友反馈。</p>`;

  fbWrap.querySelectorAll(".btn-reply-fb").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      await api(`api/feedbacks/${id}/reply`, {
        method: "POST",
        body: {
          owner_reply: document.getElementById(`fbrep-${id}`).value,
          status: document.getElementById(`fbst-${id}`).value,
        },
      });
      btn.textContent = "已送达 ✓";
      setTimeout(() => loadDashboard(), 800);
    });
  });

  if (totpEnabledFlag !== undefined) {
    document.getElementById("totp-status-box").innerHTML = totpEnabledFlag
      ? `<span class="pill" style="border-color:var(--ok);color:var(--ok)">✅ 动态口令二次验证 (2FA) 已启用</span>`
      : `<span class="pill">当前未启用 2FA（仅网关 Basic Auth + 应用主密码双层保护）</span>`;
  }
}

function collectSecretsIn(containerId) {
  const out = {};
  document.querySelectorAll(`#${containerId} input[data-secret-key]`).forEach((inp) => {
    if (inp.value && inp.value.trim()) out[inp.dataset.secretKey] = inp.value.trim();
  });
  return out;
}

document.getElementById("btn-save-models").addEventListener("click", async () => {
  const secrets = collectSecretsIn("models-secrets-list");
  const settings = {};
  [
    "primary_chat_provider",
    "openai_base_url",
    "openai_chat_model",
    "openai_deep_model",
    "gemini_chat_model",
    "gemini_multimodal_model",
    "gemini_fast_model",
    "gemini_deep_model",
    "gemini_image_model",
    "gemini_video_model",
  ].forEach((k) => {
    settings[k] = document.getElementById("set-" + k).value.trim();
  });
  await api("api/secrets", { method: "POST", body: { secrets, settings } });
  const msg = document.getElementById("save-models-msg");
  msg.textContent = "已加密保存并即时生效 ✓";
  setTimeout(() => (msg.textContent = ""), 2500);
  await loadDashboard();
});

document.getElementById("btn-save-accounts").addEventListener("click", async () => {
  const secrets = Object.assign(
    {},
    collectSecretsIn("telegram-secrets-list"),
    collectSecretsIn("platforms-secrets-list")
  );
  await api("api/secrets", { method: "POST", body: { secrets } });
  const msg = document.getElementById("save-accounts-msg");
  msg.textContent = "账号凭证已加密落盘 ✓";
  setTimeout(() => (msg.textContent = ""), 2500);
  await loadDashboard();
});

document.getElementById("btn-test-gemini").addEventListener("click", async () => {
  const st = document.getElementById("model-test-result");
  st.textContent = "正在连接 Gemini API…";
  const tempKey = document.querySelector('input[data-secret-key="gemini_api_key"]')?.value || "";
  const r = await api("api/test-connection", { method: "POST", body: { target: "gemini", temp_key: tempKey } });
  st.style.color = r.ok ? "var(--ok)" : "var(--danger)";
  st.textContent = r.detail;
});

document.getElementById("btn-test-openai").addEventListener("click", async () => {
  const st = document.getElementById("model-test-result");
  st.textContent = "正在连接 OpenAI API…";
  const tempKey = document.querySelector('input[data-secret-key="openai_api_key"]')?.value || "";
  const tempBase = document.getElementById("set-openai_base_url").value;
  const r = await api("api/test-connection", { method: "POST", body: { target: "openai", temp_key: tempKey, temp_extra: tempBase } });
  st.style.color = r.ok ? "var(--ok)" : "var(--danger)";
  st.textContent = r.detail;
});

document.getElementById("btn-test-telegram").addEventListener("click", async () => {
  const st = document.getElementById("tg-test-result");
  st.textContent = "正在呼叫 Telegram Bot…";
  const tempTok = document.querySelector('input[data-secret-key="telegram_bot_token"]')?.value || "";
  const tempChat = document.querySelector('input[data-secret-key="telegram_owner_chat_id"]')?.value || "";
  const r = await api("api/test-connection", { method: "POST", body: { target: "telegram", temp_key: tempTok, temp_extra: tempChat } });
  st.style.color = r.ok ? "var(--ok)" : "var(--danger)";
  st.textContent = r.detail;
});

document.getElementById("btn-create-invite").addEventListener("click", async () => {
  await api("api/invites", {
    method: "POST",
    body: {
      role: document.getElementById("new-invite-role").value,
      note: document.getElementById("new-invite-note").value,
    },
  });
  document.getElementById("new-invite-note").value = "";
  await loadDashboard();
});

document.getElementById("btn-pub-ann").addEventListener("click", async () => {
  const title = document.getElementById("ann-title").value.trim();
  const content = document.getElementById("ann-content").value.trim();
  if (!title || !content) {
    alert("请填写公告标题和内容");
    return;
  }
  await api("api/announcements", {
    method: "POST",
    body: {
      title,
      content,
      author_name: document.getElementById("ann-author").value.trim() || "站长",
      pinned: document.getElementById("ann-pinned").checked,
    },
  });
  document.getElementById("ann-title").value = "";
  document.getElementById("ann-content").value = "";
  document.getElementById("ann-pinned").checked = false;
  const msg = document.getElementById("ann-msg");
  msg.textContent = "公告已发布并同步到主站 ✓";
  setTimeout(() => (msg.textContent = ""), 2500);
  await loadDashboard();
});

document.getElementById("btn-save-soul").addEventListener("click", async () => {
  const traits = {};
  document.querySelectorAll("#soul-traits-sliders input[data-trait]").forEach((inp) => {
    traits[inp.dataset.trait] = parseFloat(inp.value);
  });
  await api("api/soul", {
    method: "POST",
    body: {
      name: document.getElementById("soul-name").value,
      core_identity: document.getElementById("soul-identity").value,
      traits,
      wake_start: document.getElementById("soul-wake-start").value,
      wake_end: document.getElementById("soul-wake-end").value,
    },
  });
  const msg = document.getElementById("save-soul-msg");
  msg.textContent = "灵魂种子已更新 ✓";
  setTimeout(() => (msg.textContent = ""), 2500);
  await loadDashboard();
});

document.getElementById("pw-change-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = document.getElementById("pw-msg");
  try {
    const r = await api("api/auth/change-password", {
      method: "POST",
      body: {
        current_password: document.getElementById("cur-pw").value,
        new_password: document.getElementById("new-pw").value,
      },
    });
    document.getElementById("cur-pw").value = "";
    document.getElementById("new-pw").value = "";
    msg.style.color = "var(--ok)";
    msg.textContent = r.message;
  } catch (err) {
    msg.style.color = "var(--danger)";
    msg.textContent = err.message;
  }
});

document.getElementById("btn-setup-totp").addEventListener("click", async () => {
  const r = await api("api/auth/totp/setup", { method: "POST" });
  document.getElementById("totp-secret-display").textContent = r.secret;
  document.getElementById("totp-setup-area").classList.remove("hidden");
});

document.getElementById("btn-confirm-totp").addEventListener("click", async () => {
  try {
    await api("api/auth/totp/toggle", {
      method: "POST",
      body: { code: document.getElementById("totp-verify-code").value, enable: true },
    });
    alert("动态口令二次验证 (2FA) 已成功启用！");
    document.getElementById("totp-setup-area").classList.add("hidden");
    await checkSession();
  } catch (err) {
    alert(err.message);
  }
});

document.getElementById("btn-disable-totp").addEventListener("click", async () => {
  if (!confirm("确定要关闭 2FA 动态口令吗？")) return;
  await api("api/auth/totp/toggle", { method: "POST", body: { code: "000000", enable: false } });
  await checkSession();
});

document.getElementById("btn-add-sub")?.addEventListener("click", async () => {
  const st = document.getElementById("sub-type").value;
  const name = document.getElementById("sub-name").value.trim();
  const url = document.getElementById("sub-url").value.trim();
  if (!name || !url) return alert("请填写订阅名称和链接");
  const platMap = { youtube_channel: "YouTube", bilibili_up: "Bilibili", rss: "Web", web_site: "Web" };
  await api("api/subscriptions", {
    method: "POST",
    body: { platform: platMap[st] || "Web", source_type: st, display_name: name, url },
  });
  document.getElementById("sub-name").value = "";
  document.getElementById("sub-url").value = "";
  await loadDashboard();
});

document.getElementById("btn-save-lifecycle")?.addEventListener("click", async () => {
  const lcKeys = [
    "no_surf_start",
    "no_surf_end",
    "silent_start",
    "silent_end",
    "summary_time",
    "heartbeat_interval_minutes",
    "surf_probability",
    "surf_max_items",
    "proactive_cooldown_hours",
    "proactive_probability",
    "thought_moment_probability",
    "daily_image_auto_limit",
    "daily_video_auto_limit",
    "daily_external_comment_limit",
    "max_users",
  ];
  const settings = {};
  lcKeys.forEach((k) => {
    const el = document.getElementById("lc-" + k);
    if (el) settings[k] = el.value.trim();
  });
  await api("api/secrets", { method: "POST", body: { secrets: {}, settings } });
  const msg = document.getElementById("save-lc-msg");
  msg.textContent = "生命周期配置已保存并立即热生效 ✓";
  setTimeout(() => (msg.textContent = ""), 2500);
  await loadDashboard();
});

document.querySelectorAll(".btn-life-trigger").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const act = btn.dataset.action;
    const plat = document.getElementById("trigger-platform").value || null;
    const box = document.getElementById("trigger-result-box");
    btn.disabled = true;
    box.style.color = "var(--accent)";
    box.textContent = "正在运行自主心流任务，请稍候几秒…";
    try {
      const r = await api("api/life/trigger", {
        method: "POST",
        body: { action: act, platform: plat },
      });
      box.style.color = r.ok ? "var(--ok)" : "var(--danger)";
      box.textContent = JSON.stringify(r, null, 2);
      await loadDashboard();
    } catch (err) {
      box.style.color = "var(--danger)";
      box.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
});

checkSession();
