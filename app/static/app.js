(() => {
  "use strict";

  const AVATAR_COLORS = [
    "#2563eb", "#059669", "#7c3aed", "#db2777", "#d97706",
    "#0891b2", "#4f46e5", "#0d9488", "#e11d48", "#0284c7",
  ];

  const ACTION_LABELS = {
    DRAFT_CREATED: "Tạo đơn nháp",
    DRAFT_UPDATED: "Cập nhật đơn",
    ORDER_CANCELLED: "Đã hủy",
    NEEDS_INFO: "Chờ bổ sung",
    NO_ORDER: "Không lên đơn",
    NO_DRAFT_TO_MODIFY: "Không sửa được",
    NO_DRAFT_TO_CANCEL: "Không hủy được",
  };

  const state = {
    feed: [],
    orders: [],
    pendingSessions: [],
    stats: { draft: 0, confirmed: 0, cancelled: 0, pending: 0 },
    cursor: 0,
    totalDemo: 0,
    catalog: [],
    catalogByMa: {},
    userNames: {},
    evaluation: null,
    intentFilter: "ALL",
    orderFilter: "ALL",
    showNer: true,
    autoPlayTimer: null,
    activeHistoryUserId: null,
  };

  // DOM helpers
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatVnd(amount) {
    if (typeof amount !== "number" || Number.isNaN(amount)) return "—";
    return amount.toLocaleString("vi-VN") + " đ";
  }

  function formatPct(val) {
    if (typeof val !== "number" || Number.isNaN(val)) return "—";
    return (val * 100).toFixed(2) + "%";
  }

  function formatShortTime(ts) {
    if (!ts) return "";
    const m = String(ts).match(/T(\d{2}:\d{2}:\d{2})/);
    return m ? m[1] : String(ts).slice(0, 19);
  }

  function getAvatarColor(userId) {
    let hash = 0;
    const s = String(userId || "u");
    for (let i = 0; i < s.length; i += 1) {
      hash = (hash * 31 + s.charCodeAt(i)) >>> 0;
    }
    return AVATAR_COLORS[hash % AVATAR_COLORS.length];
  }

  function getInitials(name, userId) {
    const clean = (name || "").trim();
    if (!clean) return String(userId || "KH").slice(0, 2).toUpperCase();
    const parts = clean.split(/\s+/).filter(Boolean);
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  function resolveUserName(userId, explicit) {
    return explicit || state.userNames[userId] || `Khách ${userId}`;
  }

  function countUserComments(userId) {
    let n = 0;
    for (const entry of state.feed) {
      if (entry.prediction && entry.prediction.user_id === userId) n += 1;
    }
    return n;
  }

  function renderUserIdentityHtml(userId, userName, size = "") {
    const name = resolveUserName(userId, userName);
    const initials = getInitials(name, userId);
    const color = getAvatarColor(userId);
    const cls = size ? `avatar-circle ${size}` : "avatar-circle";
    return `
      <button type="button" class="user-trigger open-user-history" data-user-id="${escapeHtml(userId)}" title="Xem lịch sử bình luận của ${escapeHtml(name)} (${escapeHtml(userId)})">
        <span class="${cls}" style="background:${color}">${escapeHtml(initials)}</span>
        <span class="user-identity">
          <span class="user-name-text">${escapeHtml(name)}</span>
          <span class="uid-pill">${escapeHtml(userId)}</span>
        </span>
      </button>
    `;
  }

  function showToast(msg, type = "info") {
    const container = $("#toastContainer");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3000);
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await resp.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = { detail: text };
    }
    if (!resp.ok) {
      const detail = (data && data.detail) || `HTTP ${resp.status}`;
      throw new Error(detail);
    }
    return data;
  }

  // Render NER highlighted text using exact Unicode codepoint offsets [start, end]
  function renderHighlightedText(rawText, entities, highlightEnabled = true) {
    if (!highlightEnabled || !entities || entities.length === 0) {
      return escapeHtml(rawText);
    }
    const chars = Array.from(rawText || "");
    const sorted = [...entities].sort((a, b) => a.start - b.start || a.end - b.end);
    let html = "";
    let pos = 0;

    for (const ent of sorted) {
      const start = Math.max(0, Math.min(chars.length, ent.start));
      const end = Math.max(start, Math.min(chars.length, ent.end));
      if (start < pos) continue;
      if (start > pos) {
        html += escapeHtml(chars.slice(pos, start).join(""));
      }
      const spanText = chars.slice(start, end).join("");
      const label = escapeHtml(ent.nhan);
      html += `<span class="ner-token ner-${label}" title="${label} [${start}:${end}]">${escapeHtml(spanText)}<span class="ner-tag">${label}</span></span>`;
      pos = end;
    }
    if (pos < chars.length) {
      html += escapeHtml(chars.slice(pos).join(""));
    }
    return html;
  }

  function stopAutoPlay() {
    if (state.autoPlayTimer) {
      clearInterval(state.autoPlayTimer);
      state.autoPlayTimer = null;
    }
    const btn = $("#btnAutoPlay");
    if (btn) {
      btn.textContent = "▶ Tự động phát";
      btn.classList.remove("is-playing");
    }
  }

  function updateProgressUI() {
    const total = state.totalDemo || 0;
    const cursor = state.cursor || 0;
    $("#streamProgressText").textContent = `${cursor} / ${total}`;
    const pct = total > 0 ? Math.min(100, (cursor / total) * 100) : 0;
    $("#streamProgressFill").style.width = `${pct}%`;

    const finished = total > 0 && cursor >= total;
    $("#btnNextComment").disabled = finished;
    $("#btnRunAll").disabled = finished;
    $("#btnAutoPlay").disabled = finished;
    if (finished) stopAutoPlay();
  }

  function renderFeed() {
    const container = $("#feedList");
    const filtered = state.feed.filter((entry) => {
      if (state.intentFilter === "ALL") return true;
      return entry.prediction && entry.prediction.intent === state.intentFilter;
    });

    $("#feedCount").textContent = String(state.feed.length);

    if (filtered.length === 0) {
      container.innerHTML = `<div class="empty-state">${
        state.feed.length === 0
          ? "Chưa có bình luận nào. Nhấn <strong>Next Comment</strong>, <strong>Tự động phát</strong> hoặc <strong>Chạy hết</strong> để mô phỏng livestream."
          : "Không có bình luận nào khớp bộ lọc đang chọn."
      }</div>`;
      return;
    }

    const itemsHtml = [...filtered]
      .reverse()
      .map((entry) => {
        const pred = entry.prediction;
        const meta = entry.metadata;
        if (meta.user_name) state.userNames[pred.user_id] = meta.user_name;

        const confPct = Math.round((meta.intent_confidence || 0) * 100);
        const cmtCount = countUserComments(pred.user_id);
        const timeStr = formatShortTime(meta.comment_timestamp);
        const actionLabel = ACTION_LABELS[meta.order_action] || meta.order_action;
        const orderSuffix = meta.draft_order_id ? ` · ${meta.draft_order_id}` : "";

        const itemParts = (pred.items || []).map((it) => {
          const segs = [
            `${it.so_luong}x ${it.san_pham || "SP"}`,
            it.mau || null,
            it.size ? `sz ${it.size}` : null,
            it.ma ? `[${it.ma}]` : null,
          ].filter(Boolean);
          return `<span class="extracted-pill">${escapeHtml(segs.join(" · "))}</span>`;
        });

        const extraParts = [
          pred.sdt ? `<span class="extracted-pill">SĐT: <strong>${escapeHtml(pred.sdt)}</strong></span>` : "",
          pred.dia_chi ? `<span class="extracted-pill">ĐC: <strong>${escapeHtml(pred.dia_chi)}</strong></span>` : "",
          pred.thieu && pred.thieu.length > 0
            ? `<span class="extracted-pill">Thiếu: <strong>${escapeHtml(pred.thieu.join(", "))}</strong></span>`
            : "",
        ].filter(Boolean);

        const extractedHtml =
          itemParts.length > 0 || extraParts.length > 0
            ? `<div class="extracted-line">${itemParts.join("")}${extraParts.join("")}</div>`
            : "";

        const followupHtml = meta.suggested_question
          ? `<div class="followup-box">
              <span><strong>Gợi ý hỏi khách:</strong> ${escapeHtml(meta.suggested_question)}</span>
              <button type="button" class="btn btn-outline btn-sm copy-reply-btn" data-reply="${escapeHtml(meta.suggested_question)}">Copy</button>
            </div>`
          : "";

        const warningHtml = meta.warning
          ? `<div class="alert alert-warning">${escapeHtml(meta.warning)}</div>`
          : "";

        const specJson = JSON.stringify(pred, null, 2);

        return `
          <article class="feed-item">
            <div class="feed-item-top">
              <div class="feed-meta-left">
                ${renderUserIdentityHtml(pred.user_id, meta.user_name, "sm")}
                <span class="cid-tag">#${escapeHtml(pred.comment_id)}</span>
                ${timeStr ? `<span class="time-text">${escapeHtml(timeStr)}</span>` : ""}
              </div>
              <div class="feed-meta-right">
                <span class="badge intent-${escapeHtml(pred.intent)}" title="Độ tin cậy ${confPct}%">${escapeHtml(pred.intent)} · ${confPct}%</span>
                <span class="badge action-${escapeHtml(meta.order_action)}">${escapeHtml(actionLabel + orderSuffix)}</span>
              </div>
            </div>

            <div class="comment-bubble">${renderHighlightedText(meta.raw_text, pred.entities, state.showNer)}</div>

            ${extractedHtml}
            ${followupHtml}
            ${warningHtml}

            <div class="feed-footer">
              <details class="json-inspector">
                <summary>Xem JSON chuẩn 8 trường</summary>
                <pre class="json-pre">${escapeHtml(specJson)}</pre>
              </details>
              <button type="button" class="history-pill-btn open-user-history" data-user-id="${escapeHtml(pred.user_id)}">
                Lịch sử (${cmtCount} cmt)
              </button>
            </div>
          </article>
        `;
      })
      .join("");

    container.innerHTML = itemsHtml;
  }

  function renderSourceCommentsBox(comments, userId, fallbackIds = []) {
    const cmtCount = countUserComments(userId);
    const list = comments && comments.length > 0 ? comments : [];
    const linesHtml =
      list.length > 0
        ? list
            .map(
              (c) => `
              <div class="customer-comment-line">
                <span class="customer-comment-meta">${escapeHtml(c.comment_id)}${c.timestamp ? ` · ${escapeHtml(formatShortTime(c.timestamp))}` : ""}</span>
                <span>“${escapeHtml(c.content)}”</span>
              </div>`
            )
            .join("")
        : `<div class="customer-comment-line"><span class="customer-comment-meta">${escapeHtml(fallbackIds.join(", "))}</span></div>`;

    return `
      <div class="customer-comments-box">
        <div class="customer-comments-title">
          <span>Bình luận của khách (${list.length || fallbackIds.length})</span>
          <button type="button" class="link-btn open-user-history" data-user-id="${escapeHtml(userId)}">
            Xem tất cả (${cmtCount} cmt) &rarr;
          </button>
        </div>
        ${linesHtml}
      </div>
    `;
  }

  function renderPending() {
    const container = $("#pendingList");
    $("#pendingCount").textContent = String(state.pendingSessions.length);

    if (state.pendingSessions.length === 0) {
      container.innerHTML = `<div class="empty-state compact">Không có khách nào đang chờ bổ sung thông tin.</div>`;
      return;
    }

    container.innerHTML = state.pendingSessions
      .map((sess) => {
        if (sess.user_name) state.userNames[sess.user_id] = sess.user_name;
        const itemsText =
          (sess.items || [])
            .map((it) => `${it.so_luong}x ${it.san_pham || "?"} (${it.mau || "?"}, ${it.size || "?"})${it.ma ? ` [${it.ma}]` : ""}`)
            .join(" | ") || "Chưa có sản phẩm";

        const warnHtml = [
          ...(sess.stock_warnings || []).map((w) => `<div class="alert alert-warning">${escapeHtml(w)}</div>`),
          ...(sess.catalog_warnings || []).map((w) => `<div class="alert alert-catalog">${escapeHtml(w)}</div>`),
        ].join("");

        return `
          <div class="pending-item">
            <div class="feed-item-top">
              <div class="feed-meta-left">
                ${renderUserIdentityHtml(sess.user_id, sess.user_name, "sm")}
                <span class="badge badge-needs-info">NEEDS_INFO</span>
              </div>
              <button type="button" class="history-pill-btn open-user-history" data-user-id="${escapeHtml(sess.user_id)}">
                Lịch sử (${countUserComments(sess.user_id)} cmt)
              </button>
            </div>
            ${renderSourceCommentsBox(sess.source_comments, sess.user_id, sess.source_comment_ids)}
            <div class="extracted-line">
              <span class="extracted-pill">${escapeHtml(itemsText)}</span>
              ${sess.sdt ? `<span class="extracted-pill">SĐT: <strong>${escapeHtml(sess.sdt)}</strong></span>` : ""}
              ${sess.dia_chi ? `<span class="extracted-pill">ĐC: <strong>${escapeHtml(sess.dia_chi)}</strong></span>` : ""}
            </div>
            <div class="hint-text">Còn thiếu: <strong>${escapeHtml((sess.thieu || []).join(", "))}</strong></div>
            ${warnHtml}
            ${
              sess.suggested_question
                ? `<div class="followup-box">
                    <span>${escapeHtml(sess.suggested_question)}</span>
                    <button type="button" class="btn btn-outline btn-sm copy-reply-btn" data-reply="${escapeHtml(sess.suggested_question)}">Copy</button>
                  </div>`
                : ""
            }
            <div class="pending-actions">
              <span class="hint-text">Người bán có thể bổ sung tay ngay:</span>
              <div class="btn-group">
                <button type="button" class="btn btn-outline btn-sm cancel-pending-btn" data-user-id="${escapeHtml(sess.user_id)}">Bỏ qua</button>
                <button type="button" class="btn btn-primary btn-sm edit-pending-btn" data-user-id="${escapeHtml(sess.user_id)}">Bổ sung &amp; Lên đơn</button>
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderOrders() {
    $("#kpiPending").textContent = String(state.stats.pending || 0);
    $("#kpiDraft").textContent = String(state.stats.draft || 0);
    $("#kpiConfirmed").textContent = String(state.stats.confirmed || 0);
    $("#kpiCancelled").textContent = String(state.stats.cancelled || 0);

    const container = $("#ordersList");
    const filtered = state.orders.filter((o) => {
      if (state.orderFilter === "ALL") return true;
      return o.status === state.orderFilter;
    });

    if (filtered.length === 0) {
      container.innerHTML = `<div class="empty-state">${
        state.orders.length === 0
          ? "Chưa có đơn hàng nào được tạo."
          : "Không có đơn hàng nào thuộc trạng thái đang lọc."
      }</div>`;
      return;
    }

    const ordered = [...filtered].sort((a, b) => {
      if (a.status === "DRAFT" && b.status !== "DRAFT") return -1;
      if (a.status !== "DRAFT" && b.status === "DRAFT") return 1;
      return b.order_id.localeCompare(a.order_id);
    });

    container.innerHTML = ordered
      .map((order) => {
        if (order.user_name) state.userNames[order.user_id] = order.user_name;
        const backendPrices = Array.isArray(order.item_prices) ? order.item_prices : [];
        const backendStock = Array.isArray(order.item_stock) ? order.item_stock : [];
        let estTotal = typeof order.estimated_total === "number" ? order.estimated_total : 0;
        let hasPrice = typeof order.estimated_total === "number";

        const rowsHtml = (order.items || [])
          .map((it, idx) => {
            const cat = it.ma ? state.catalogByMa[it.ma] : null;
            let priceCell = "—";
            const linePrice =
              typeof backendPrices[idx] === "number"
                ? backendPrices[idx]
                : cat && typeof cat.gia === "number"
                ? cat.gia * it.so_luong
                : null;
            if (typeof linePrice === "number") {
              if (typeof order.estimated_total !== "number") {
                hasPrice = true;
                estTotal += linePrice;
              }
              priceCell = formatVnd(linePrice);
            }

            const availStock =
              typeof backendStock[idx] === "number"
                ? backendStock[idx]
                : cat && typeof cat.ton_kho === "number"
                ? cat.ton_kho
                : null;
            let stockCell = "";
            if (availStock !== null && order.status === "DRAFT") {
              if (it.so_luong > availStock) {
                stockCell = ` <span class="stock-pill is-short">Thiếu (còn ${availStock})</span>`;
              } else if (availStock <= 5) {
                stockCell = ` <span class="stock-pill is-low">Còn ${availStock}</span>`;
              } else {
                stockCell = ` <span class="stock-pill">Còn ${availStock}</span>`;
              }
            }

            return `
              <tr>
                <td>${escapeHtml(it.san_pham || "—")}</td>
                <td>${it.ma ? `<span class="sku-pill">${escapeHtml(it.ma)}</span>${stockCell}` : '<span class="conf-text">Chưa định danh</span>'}</td>
                <td>${escapeHtml(it.mau || "—")}</td>
                <td>${escapeHtml(it.size || "—")}</td>
                <td><strong>${it.so_luong}</strong></td>
                <td>${priceCell}</td>
              </tr>
            `;
          })
          .join("");

        const dupBadge =
          order.duplicate_warning && order.status !== "CANCELLED"
            ? `<span class="badge badge-duplicate">TRÙNG ĐƠN</span>`
            : "";

        const autoFillBadge = order.auto_filled_contact
          ? `<span class="badge badge-autofill" title="SĐT hoặc địa chỉ được lấy tự động từ đơn trước của khách này">SĐT/ĐC từ đơn trước</span>`
          : "";

        const alertsHtml =
          order.status === "DRAFT"
            ? [
                ...(order.stock_warnings || []).map((w) => `<div class="alert alert-warning">${escapeHtml(w)}</div>`),
                ...(order.catalog_warnings || []).map((w) => `<div class="alert alert-catalog">${escapeHtml(w)}</div>`),
              ].join("")
            : "";

        const totalNote = hasPrice
          ? `Tạm tính: <strong>${formatVnd(estTotal)}</strong>${order.price_complete === false ? ' <span class="conf-text">(thiếu SKU)</span>' : ""}`
          : "";

        const historyHtml = (order.history || [])
          .map((h) => `<li><strong>${escapeHtml(h.action)}</strong>${h.comment_id ? ` (${escapeHtml(h.comment_id)})` : ""}: ${escapeHtml(h.detail)}</li>`)
          .join("");

        let actionsHtml = "";
        if (order.status === "DRAFT") {
          actionsHtml = `
            <div class="btn-group">
              <button type="button" class="btn btn-outline btn-sm edit-order-btn" data-order-id="${escapeHtml(order.order_id)}">Sửa đơn</button>
              <button type="button" class="btn btn-danger-outline btn-sm cancel-order-btn" data-order-id="${escapeHtml(order.order_id)}">Hủy đơn</button>
              <button type="button" class="btn btn-success btn-sm confirm-order-btn" data-order-id="${escapeHtml(order.order_id)}">Xác nhận chốt đơn</button>
            </div>
          `;
        } else if (order.status === "CONFIRMED") {
          actionsHtml = `<span class="lock-note">Đã xác nhận bởi người bán (bất biến)</span>`;
        } else {
          actionsHtml = `<span class="cancel-note">Đơn đã hủy</span>`;
        }

        return `
          <article class="order-card is-${escapeHtml(order.status.toLowerCase())}">
            <div class="order-header">
              <div class="feed-meta-left">
                ${renderUserIdentityHtml(order.user_id, order.user_name, "sm")}
                <span class="order-id">${escapeHtml(order.order_id)}</span>
                <span class="badge status-${escapeHtml(order.status)}">${escapeHtml(order.status)}</span>
                ${dupBadge}
                ${autoFillBadge}
              </div>
              <span class="conf-text">${totalNote}</span>
            </div>

            ${renderSourceCommentsBox(order.source_comments, order.user_id, order.source_comment_ids)}
            ${alertsHtml}

            <table class="order-items-table">
              <thead>
                <tr>
                  <th>Sản phẩm</th>
                  <th>SKU</th>
                  <th>Màu</th>
                  <th>Size</th>
                  <th>SL</th>
                  <th>Tạm tính</th>
                </tr>
              </thead>
              <tbody>${rowsHtml}</tbody>
            </table>

            <div class="order-contact">
              <span><strong>SĐT:</strong> ${escapeHtml(order.sdt || "—")}</span>
              <span><strong>Địa chỉ:</strong> ${escapeHtml(order.dia_chi || "—")}</span>
            </div>

            <div class="order-actions">
              <details>
                <summary class="hint-text" style="cursor:pointer;">Nhật ký đơn (${(order.history || []).length})</summary>
                <ul class="history-list">${historyHtml}</ul>
              </details>
              ${actionsHtml}
            </div>
          </article>
        `;
      })
      .join("");
  }

  async function openUserHistoryDrawer(userId) {
    if (!userId) return;
    state.activeHistoryUserId = userId;
    const backdrop = $("#historyDrawerBackdrop");
    const body = $("#historyDrawerBody");
    backdrop.classList.remove("hidden");
    body.innerHTML = `<div class="empty-state compact">Đang tải lịch sử bình luận của ${escapeHtml(userId)}...</div>`;

    try {
      const data = await apiFetch(`/api/users/${encodeURIComponent(userId)}/history`);
      const name = data.user_name || resolveUserName(userId);
      state.userNames[userId] = name;

      const avatar = $("#drawerAvatar");
      avatar.textContent = getInitials(name, userId);
      avatar.style.background = getAvatarColor(userId);
      $("#historyDrawerTitle").textContent = name;
      $("#historyDrawerSub").textContent = `ID: ${userId} · ${data.comment_count} bình luận · ${(data.orders || []).length} đơn hàng`;

      const timelineHtml =
        (data.comments || []).length > 0
          ? data.comments
              .map((entry) => {
                const pred = entry.prediction;
                const meta = entry.metadata;
                const ts = formatShortTime(meta.comment_timestamp);
                const actionLabel = ACTION_LABELS[meta.order_action] || meta.order_action;
                const orderTag = meta.draft_order_id ? ` · ${meta.draft_order_id}` : "";
                return `
                  <div class="timeline-item">
                    <div class="timeline-top">
                      <div class="feed-meta-left">
                        <span class="cid-tag">#${escapeHtml(pred.comment_id)}</span>
                        ${ts ? `<span class="time-text">${escapeHtml(ts)}</span>` : ""}
                      </div>
                      <div class="feed-meta-right">
                        <span class="badge intent-${escapeHtml(pred.intent)}">${escapeHtml(pred.intent)}</span>
                        <span class="badge action-${escapeHtml(meta.order_action)}">${escapeHtml(actionLabel + orderTag)}</span>
                      </div>
                    </div>
                    <div class="timeline-content">${renderHighlightedText(meta.raw_text, pred.entities, state.showNer)}</div>
                  </div>
                `;
              })
              .join("")
          : `<div class="empty-state compact">Khách này chưa có bình luận nào trong phiên hiện tại.</div>`;

      const ordersHtml =
        (data.orders || []).length > 0
          ? data.orders
              .map((ord) => {
                const itemsStr = (ord.items || [])
                  .map((it) => `${it.so_luong}x ${it.san_pham || "SP"} (${it.mau || "?"}, ${it.size || "?"})${it.ma ? ` [${it.ma}]` : ""}`)
                  .join(", ");
                const quickConfirm =
                  ord.status === "DRAFT"
                    ? `<div class="btn-group" style="margin-top:8px;">
                        <button type="button" class="btn btn-outline btn-sm edit-order-btn" data-order-id="${escapeHtml(ord.order_id)}">Sửa đơn</button>
                        <button type="button" class="btn btn-success btn-sm confirm-order-btn" data-order-id="${escapeHtml(ord.order_id)}">Xác nhận chốt đơn</button>
                      </div>`
                    : "";
                return `
                  <div class="order-card is-${escapeHtml(ord.status.toLowerCase())}">
                    <div class="order-header" style="margin-bottom:6px;">
                      <span class="order-id">${escapeHtml(ord.order_id)}</span>
                      <span class="badge status-${escapeHtml(ord.status)}">${escapeHtml(ord.status)}</span>
                    </div>
                    <div style="font-size:12.5px;margin-bottom:4px;">${escapeHtml(itemsStr)}</div>
                    <div class="hint-text">SĐT: ${escapeHtml(ord.sdt || "—")} · ĐC: ${escapeHtml(ord.dia_chi || "—")}</div>
                    ${quickConfirm}
                  </div>
                `;
              })
              .join("")
          : `<div class="empty-state compact">Chưa có đơn hàng nào của khách này.</div>`;

      const pendingHtml = data.pending_session
        ? `
          <div>
            <h4 class="drawer-section-title">Phiên đang chờ bổ sung</h4>
            <div class="pending-item">
              <div class="hint-text" style="margin-bottom:4px;">Còn thiếu: <strong>${escapeHtml((data.pending_session.thieu || []).join(", "))}</strong></div>
              ${data.pending_session.suggested_question ? `<div style="font-size:12.5px;">${escapeHtml(data.pending_session.suggested_question)}</div>` : ""}
            </div>
          </div>
        `
        : "";

      body.innerHTML = `
        <div>
          <h4 class="drawer-section-title">Lịch sử bình luận (${data.comment_count})</h4>
          <div class="timeline">${timelineHtml}</div>
        </div>
        ${pendingHtml}
        <div>
          <h4 class="drawer-section-title">Đơn hàng liên quan (${(data.orders || []).length})</h4>
          <div class="orders-list" style="max-height:none;">${ordersHtml}</div>
        </div>
      `;
    } catch (err) {
      body.innerHTML = `<div class="alert alert-warning">Không tải được lịch sử: ${escapeHtml(err.message)}</div>`;
    }
  }

  function closeUserHistoryDrawer() {
    state.activeHistoryUserId = null;
    $("#historyDrawerBackdrop").classList.add("hidden");
  }

  function renderEvaluation() {
    const container = $("#evaluationContent");
    const ev = state.evaluation;
    if (!ev) {
      container.innerHTML = `<div class="empty-state">Không tìm thấy báo cáo đánh giá.</div>`;
      return;
    }

    const intent = ev.intent_classification || {};
    const abl = ev.ablation || {};
    const noPos = abl.no_pos || {};
    const withPos = abl.with_pos || {};
    const hybrid = abl.hybrid_with_pos || {};
    const delta = ev.pos_ablation_delta || {};
    const cats = ev.category_breakdown || {};
    const iaa = ev.iaa || {};

    const intentRows = Object.entries(intent.per_class || {})
      .map(
        ([cls, m]) => `
        <tr>
          <td><span class="badge intent-${escapeHtml(cls)}">${escapeHtml(cls)}</span></td>
          <td>${formatPct(m.precision)}</td>
          <td>${formatPct(m.recall)}</td>
          <td><strong>${formatPct(m.f1)}</strong></td>
          <td>${m.support}</td>
        </tr>`
      )
      .join("");

    const catRows = Object.entries(cats)
      .map(
        ([cat, d]) => `
        <tr>
          <td><strong>${escapeHtml(cat)}</strong></td>
          <td>${d.count}</td>
          <td>${formatPct(d.intent_accuracy)}</td>
          <td>${formatPct(d.no_pos && d.no_pos.span_ner_f1)}</td>
          <td>${formatPct(d.hybrid_with_pos && d.hybrid_with_pos.span_ner_f1)}</td>
          <td>${formatPct(d.no_pos && d.no_pos.exact_order_match_rate)}</td>
          <td><strong>${formatPct(d.hybrid_with_pos && d.hybrid_with_pos.exact_order_match_rate)}</strong></td>
        </tr>`
      )
      .join("");

    container.innerHTML = `
      <div class="eval-grid">
        <div class="metric-card">
          <div class="metric-title">Held-out Test Set</div>
          <div class="metric-big">${ev.dataset ? ev.dataset.test_samples : "—"} mẫu</div>
          <div class="hint-text">Tách biệt hoàn toàn khỏi tập train &amp; từ điển</div>
        </div>
        <div class="metric-card">
          <div class="metric-title">Intent Macro-F1</div>
          <div class="metric-big">${formatPct(intent.macro_f1)}</div>
          <div class="hint-text">Accuracy: ${formatPct(intent.accuracy)}</div>
        </div>
        <div class="metric-card">
          <div class="metric-title">Span NER F1 (Hybrid + POS)</div>
          <div class="metric-big">${formatPct(hybrid.span_ner_f1)}</div>
          <div class="hint-text">POS gain vs No-POS: +${formatPct(delta.hybrid_ner_f1_gain_over_nopos)}</div>
        </div>
        <div class="metric-card">
          <div class="metric-title">Exact Order Match (End-to-End)</div>
          <div class="metric-big">${formatPct(hybrid.exact_order_match_rate)}</div>
          <div class="hint-text">POS gain vs No-POS: <strong>+${formatPct(delta.hybrid_e2e_gain_over_nopos)}</strong></div>
        </div>
      </div>

      <section class="card">
        <div class="card-header">
          <div>
            <h2>So sánh POS Ablation: No-POS vs With-POS vs Hybrid + POS</h2>
            <p class="hint-text">Đánh giá ảnh hưởng của đặc trưng POS-tag (underthesea) lên Span NER F1 và End-to-End Exact Order Match</p>
          </div>
        </div>
        <div class="eval-grid">
          <div>
            <h4>Span-level NER F1</h4>
            <div class="ablation-bar-row">
              <span>no_pos</span>
              <div class="bar-track"><div class="bar-fill" style="width:${(noPos.span_ner_f1 || 0) * 100}%"></div></div>
              <strong>${formatPct(noPos.span_ner_f1)}</strong>
            </div>
            <div class="ablation-bar-row">
              <span>with_pos</span>
              <div class="bar-track"><div class="bar-fill pos" style="width:${(withPos.span_ner_f1 || 0) * 100}%"></div></div>
              <strong>${formatPct(withPos.span_ner_f1)}</strong>
            </div>
            <div class="ablation-bar-row">
              <span>hybrid_with_pos</span>
              <div class="bar-track"><div class="bar-fill pos" style="width:${(hybrid.span_ner_f1 || 0) * 100}%"></div></div>
              <strong>${formatPct(hybrid.span_ner_f1)}</strong>
            </div>
          </div>
          <div>
            <h4>End-to-End Exact Order Match</h4>
            <div class="ablation-bar-row">
              <span>no_pos</span>
              <div class="bar-track"><div class="bar-fill" style="width:${(noPos.exact_order_match_rate || 0) * 100}%"></div></div>
              <strong>${formatPct(noPos.exact_order_match_rate)}</strong>
            </div>
            <div class="ablation-bar-row">
              <span>with_pos</span>
              <div class="bar-track"><div class="bar-fill pos" style="width:${(withPos.exact_order_match_rate || 0) * 100}%"></div></div>
              <strong>${formatPct(withPos.exact_order_match_rate)}</strong>
            </div>
            <div class="ablation-bar-row">
              <span>hybrid_with_pos</span>
              <div class="bar-track"><div class="bar-fill pos" style="width:${(hybrid.exact_order_match_rate || 0) * 100}%"></div></div>
              <strong>${formatPct(hybrid.exact_order_match_rate)}</strong>
            </div>
          </div>
        </div>
      </section>

      <div class="eval-grid">
        <section class="card">
          <div class="card-header"><h2>Intent Classification (Per Class)</h2></div>
          <div class="table-scroll">
            <table class="data-table">
              <thead><tr><th>Intent</th><th>Precision</th><th>Recall</th><th>F1</th><th>Support</th></tr></thead>
              <tbody>${intentRows}</tbody>
            </table>
          </div>
        </section>

        <section class="card">
          <div class="card-header">
            <div>
              <h2>IAA Consistency Check (50 mẫu)</h2>
              <p class="hint-text">Phương pháp: ${escapeHtml(iaa.methodology || "simulated_dual_pass_consistency_check")}</p>
            </div>
          </div>
          <p><strong>Intent Agreement:</strong> ${formatPct(iaa.intent_agreement)} (Cohen's κ = ${iaa.intent_cohens_kappa ?? "—"})</p>
          <p><strong>Entity Span F1:</strong> ${formatPct(iaa.entity_span_f1)}</p>
        </section>
      </div>

      <section class="card">
        <div class="card-header"><h2>Phân tích theo nhóm ca khó (Hard-Case Category Breakdown)</h2></div>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>Nhóm ca</th>
                <th>Số mẫu</th>
                <th>Intent Acc</th>
                <th>NER F1 (No-POS)</th>
                <th>NER F1 (Hybrid+POS)</th>
                <th>E2E Match (No-POS)</th>
                <th>E2E Match (Hybrid+POS)</th>
              </tr>
            </thead>
            <tbody>${catRows}</tbody>
          </table>
        </div>
      </section>
    `;
  }

  function renderCatalog(query = "") {
    const q = query.trim().toLowerCase();
    const tbody = $("#catalogTableBody");
    const rows = state.catalog.filter((it) => {
      if (!q) return true;
      return (
        it.ma.toLowerCase().includes(q) ||
        it.ten.toLowerCase().includes(q) ||
        it.mau.toLowerCase().includes(q) ||
        it.size.toLowerCase().includes(q)
      );
    });

    tbody.innerHTML = rows
      .map((it) => {
        const stockBadge =
          it.ton_kho <= 0
            ? `<span class="stock-pill is-short">Hết hàng (0)</span>`
            : it.ton_kho <= 5
            ? `<span class="stock-pill is-low">${it.ton_kho}</span>`
            : `<span class="stock-pill">${it.ton_kho}</span>`;
        return `
        <tr>
          <td><span class="sku-pill">${escapeHtml(it.ma)}</span></td>
          <td><strong>${escapeHtml(it.ten)}</strong></td>
          <td>${escapeHtml(it.mau)}</td>
          <td>${escapeHtml(it.size)}</td>
          <td>${formatVnd(it.gia)}</td>
          <td>${stockBadge}</td>
        </tr>`;
      })
      .join("");
  }

  // Modal helpers
  function createEditItemRow(item = {}) {
    const block = document.createElement("div");
    block.className = "edit-item-block";

    const skuOptions = [
      `<option value="">— Chọn nhanh từ danh mục SKU (tự điền tên/màu/size) —</option>`,
      ...state.catalog.map((c) => {
        const sel = item.ma && item.ma.toUpperCase() === c.ma ? "selected" : "";
        return `<option value="${escapeHtml(c.ma)}" ${sel}>${escapeHtml(c.ma)} · ${escapeHtml(c.ten)} · ${escapeHtml(c.mau)} · ${escapeHtml(c.size)} (${formatVnd(c.gia)} | còn ${c.ton_kho})</option>`;
      }),
    ].join("");

    block.innerHTML = `
      <select class="item-sku-picker" title="Chọn nhanh SKU từ danh mục">${skuOptions}</select>
      <div class="edit-item-row">
        <input type="text" class="item-sp" placeholder="Tên sản phẩm" value="${escapeHtml(item.san_pham || "")}" />
        <input type="text" class="item-ma" placeholder="Mã SKU" value="${escapeHtml(item.ma || "")}" />
        <input type="text" class="item-mau" placeholder="Màu" value="${escapeHtml(item.mau || "")}" />
        <input type="text" class="item-size" placeholder="Size" value="${escapeHtml(item.size || "")}" />
        <input type="number" class="item-sl" min="1" value="${item.so_luong || 1}" />
        <button type="button" class="btn btn-danger-outline btn-sm remove-row-btn" title="Xóa dòng">&times;</button>
      </div>
    `;

    block.querySelector(".item-sku-picker").addEventListener("change", (e) => {
      const ma = e.target.value;
      const cat = state.catalogByMa[ma];
      if (!cat) return;
      block.querySelector(".item-sp").value = cat.ten;
      block.querySelector(".item-ma").value = cat.ma;
      block.querySelector(".item-mau").value = cat.mau;
      block.querySelector(".item-size").value = cat.size;
    });

    block.querySelector(".remove-row-btn").addEventListener("click", () => {
      block.remove();
    });
    return block;
  }

  function openEditModal(orderId) {
    const order = state.orders.find((o) => o.order_id === orderId);
    if (!order) return;
    const uname = resolveUserName(order.user_id, order.user_name);
    $("#editMode").value = "order";
    $("#editOrderId").value = order.order_id;
    $("#editPendingUserId").value = "";
    $("#editModalTitle").textContent = `Chỉnh sửa đơn ${order.order_id} — ${uname} (${order.user_id})`;
    $("#btnSaveModal").textContent = "Lưu thay đổi (Save Draft)";
    $("#editSdt").required = true;
    $("#editDiaChi").required = true;
    $("#editSdt").value = order.sdt || "";
    $("#editDiaChi").value = order.dia_chi || "";
    $("#editModalError").classList.add("hidden");

    const container = $("#editItemsContainer");
    container.innerHTML = "";
    (order.items || []).forEach((it) => container.appendChild(createEditItemRow(it)));

    $("#editModalBackdrop").classList.remove("hidden");
  }

  function openPendingEditModal(userId) {
    const sess = state.pendingSessions.find((s) => s.user_id === userId);
    if (!sess) return;
    const uname = resolveUserName(sess.user_id, sess.user_name);
    $("#editMode").value = "pending";
    $("#editOrderId").value = "";
    $("#editPendingUserId").value = sess.user_id;
    $("#editModalTitle").textContent = `Bổ sung thông tin — ${uname} (${sess.user_id})`;
    $("#btnSaveModal").textContent = "Lưu & Lên đơn DRAFT (nếu đủ)";
    $("#editSdt").required = false;
    $("#editDiaChi").required = false;
    $("#editSdt").value = sess.sdt || "";
    $("#editDiaChi").value = sess.dia_chi || "";
    $("#editModalError").classList.add("hidden");

    const container = $("#editItemsContainer");
    container.innerHTML = "";
    if ((sess.items || []).length > 0) {
      sess.items.forEach((it) => container.appendChild(createEditItemRow(it)));
    } else {
      container.appendChild(createEditItemRow({ so_luong: 1 }));
    }

    $("#editModalBackdrop").classList.remove("hidden");
  }

  function closeEditModal() {
    $("#editModalBackdrop").classList.add("hidden");
  }

  // Refresh state from backend
  async function refreshCatalog() {
    const catResp = await apiFetch("/api/catalog");
    state.catalog = catResp.items || [];
    state.catalogByMa = {};
    for (const it of state.catalog) {
      state.catalogByMa[it.ma] = it;
    }
    renderCatalog($("#catalogSearch") ? $("#catalogSearch").value : "");
  }

  async function refreshOrdersAndFeed() {
    const [ordersResp, feedResp] = await Promise.all([apiFetch("/api/orders"), apiFetch("/api/feed")]);
    state.orders = ordersResp.orders || [];
    state.pendingSessions = ordersResp.pending_sessions || [];
    state.stats = ordersResp.stats || {};
    state.feed = feedResp.feed || [];
    state.cursor = feedResp.cursor || 0;
    state.totalDemo = feedResp.total || 0;

    updateProgressUI();
    renderFeed();
    renderPending();
    renderOrders();

    if (state.activeHistoryUserId && !$("#historyDrawerBackdrop").classList.contains("hidden")) {
      openUserHistoryDrawer(state.activeHistoryUserId);
    }
  }

  async function init() {
    try {
      const [catResp, demoResp, evalResp] = await Promise.all([
        apiFetch("/api/catalog"),
        apiFetch("/api/comments/demo").catch(() => null),
        apiFetch("/api/evaluation").catch(() => null),
      ]);
      state.catalog = catResp.items || [];
      state.catalogByMa = {};
      for (const it of state.catalog) {
        state.catalogByMa[it.ma] = it;
      }
      if (demoResp && demoResp.user_names) {
        state.userNames = { ...demoResp.user_names };
      }
      state.evaluation = evalResp;
      renderCatalog();
      renderEvaluation();
      await refreshOrdersAndFeed();
    } catch (err) {
      showToast(`Lỗi khởi tạo dữ liệu: ${err.message}`, "error");
    }
  }

  // Event listeners
  const TAB_TITLES = {
    workspace: "Bàn chốt đơn Livestream",
    catalog: "Danh mục SKU & Tồn kho",
    evaluation: "Đánh giá mô hình & POS Ablation",
  };

  $$(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".nav-tab").forEach((b) => b.classList.remove("active"));
      $$(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      const target = btn.dataset.tab;
      $(`#tab-${target}`).classList.add("active");
      if ($("#pageTitle") && TAB_TITLES[target]) {
        $("#pageTitle").textContent = TAB_TITLES[target];
      }
    });
  });

  $("#btnTogglePresets").addEventListener("click", () => {
    $("#presetRow").classList.toggle("hidden");
  });

  $("#toggleNerHighlight").addEventListener("change", (e) => {
    state.showNer = Boolean(e.target.checked);
    $("#nerLegend").classList.toggle("hidden", !state.showNer);
    renderFeed();
  });

  $("#inputUserId").addEventListener("input", (e) => {
    const uid = e.target.value.trim();
    if (uid && state.userNames[uid]) {
      $("#inputUserName").value = state.userNames[uid];
    }
  });

  $("#feedFilters").addEventListener("click", (e) => {
    const btn = e.target.closest(".filter-pill");
    if (!btn) return;
    $$("#feedFilters .filter-pill").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.intentFilter = btn.dataset.intent;
    renderFeed();
  });

  $("#orderFilters").addEventListener("click", (e) => {
    const btn = e.target.closest(".filter-pill");
    if (!btn) return;
    $$("#orderFilters .filter-pill").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.orderFilter = btn.dataset.status;
    renderOrders();
  });

  $$(".kpi-box[data-kpi-status]").forEach((box) => {
    box.addEventListener("click", () => {
      const targetStatus = box.dataset.kpiStatus;
      state.orderFilter = state.orderFilter === targetStatus ? "ALL" : targetStatus;
      $$("#orderFilters .filter-pill").forEach((b) => {
        b.classList.toggle("active", b.dataset.status === state.orderFilter);
      });
      renderOrders();
    });
  });

  $$(".kpi-box[data-kpi-filter='PENDING']").forEach((box) => {
    box.addEventListener("click", () => {
      $("#pendingSection").scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });

  async function stepNextComment() {
    const res = await apiFetch("/api/stream/next", { method: "POST" });
    await refreshOrdersAndFeed();
    if (res.done) {
      stopAutoPlay();
      showToast("Đã xử lý hết danh sách bình luận demo.", "info");
    }
    return res;
  }

  $("#btnNextComment").addEventListener("click", async () => {
    try {
      await stepNextComment();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#btnAutoPlay").addEventListener("click", () => {
    if (state.autoPlayTimer) {
      stopAutoPlay();
      return;
    }
    const btn = $("#btnAutoPlay");
    btn.textContent = "⏸ Tạm dừng";
    btn.classList.add("is-playing");
    stepNextComment().catch((err) => {
      stopAutoPlay();
      showToast(err.message, "error");
    });
    state.autoPlayTimer = setInterval(() => {
      stepNextComment().catch((err) => {
        stopAutoPlay();
        showToast(err.message, "error");
      });
    }, 850);
  });

  $("#btnRunAll").addEventListener("click", async () => {
    stopAutoPlay();
    try {
      const res = await apiFetch("/api/stream/run", { method: "POST" });
      await refreshOrdersAndFeed();
      showToast(`Đã xử lý ${res.processed} bình luận còn lại.`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#btnResetStream").addEventListener("click", async () => {
    stopAutoPlay();
    closeUserHistoryDrawer();
    try {
      await apiFetch("/api/stream/reset", { method: "POST" });
      await refreshCatalog();
      await refreshOrdersAndFeed();
      showToast("Đã reset toàn bộ livestream, tồn kho & đơn hàng.", "info");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#analyzeForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const userId = $("#inputUserId").value.trim();
    const userName = $("#inputUserName").value.trim();
    const content = $("#inputContent").value.trim();
    if (!userId || !content) return;
    if (userName) state.userNames[userId] = userName;
    try {
      await apiFetch("/api/analyze", {
        method: "POST",
        body: JSON.stringify({
          user_id: userId,
          user_name: userName || null,
          content,
        }),
      });
      $("#inputContent").value = "";
      await refreshOrdersAndFeed();
    } catch (err) {
      showToast(`Lỗi phân tích: ${err.message}`, "error");
    }
  });

  $$(".preset-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const uid = chip.dataset.user || "u_demo";
      const uname = chip.dataset.name || resolveUserName(uid);
      $("#inputUserId").value = uid;
      $("#inputUserName").value = uname;
      $("#inputContent").value = chip.dataset.text || "";
      $("#inputContent").focus();
    });
  });

  // Delegated click handlers
  document.addEventListener("click", async (e) => {
    const histTrigger = e.target.closest(".open-user-history");
    if (histTrigger) {
      openUserHistoryDrawer(histTrigger.dataset.userId);
      return;
    }

    const copyBtn = e.target.closest(".copy-reply-btn");
    if (copyBtn) {
      const txt = copyBtn.dataset.reply || "";
      try {
        await navigator.clipboard.writeText(txt);
        showToast("Đã copy câu hỏi gợi ý.", "success");
      } catch {
        showToast(txt, "info");
      }
      return;
    }

    const editBtn = e.target.closest(".edit-order-btn");
    if (editBtn) {
      openEditModal(editBtn.dataset.orderId);
      return;
    }

    const editPendBtn = e.target.closest(".edit-pending-btn");
    if (editPendBtn) {
      openPendingEditModal(editPendBtn.dataset.userId);
      return;
    }

    const cancelPendBtn = e.target.closest(".cancel-pending-btn");
    if (cancelPendBtn) {
      const uid = cancelPendBtn.dataset.userId;
      try {
        await apiFetch(`/api/pending/${encodeURIComponent(uid)}/cancel`, { method: "POST" });
        await refreshOrdersAndFeed();
        showToast(`Đã bỏ qua phiên chờ của ${uid}.`, "info");
      } catch (err) {
        showToast(err.message, "error");
      }
      return;
    }

    const confirmBtn = e.target.closest(".confirm-order-btn");
    if (confirmBtn) {
      const orderId = confirmBtn.dataset.orderId;
      try {
        await apiFetch(`/api/orders/${encodeURIComponent(orderId)}/confirm`, { method: "POST" });
        await refreshCatalog();
        await refreshOrdersAndFeed();
        showToast(`Đã xác nhận chốt đơn ${orderId} và cập nhật tồn kho.`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
      return;
    }

    const cancelBtn = e.target.closest(".cancel-order-btn");
    if (cancelBtn) {
      const orderId = cancelBtn.dataset.orderId;
      try {
        await apiFetch(`/api/orders/${encodeURIComponent(orderId)}/cancel`, { method: "POST" });
        await refreshOrdersAndFeed();
        showToast(`Đã hủy đơn ${orderId} (CANCELLED).`, "info");
      } catch (err) {
        showToast(err.message, "error");
      }
    }
  });

  // Drawer & Modal events
  $("#btnCloseDrawer").addEventListener("click", closeUserHistoryDrawer);
  $("#historyDrawerBackdrop").addEventListener("click", (e) => {
    if (e.target === $("#historyDrawerBackdrop")) closeUserHistoryDrawer();
  });

  $("#btnCloseModal").addEventListener("click", closeEditModal);
  $("#btnCancelModal").addEventListener("click", closeEditModal);
  $("#editModalBackdrop").addEventListener("click", (e) => {
    if (e.target === $("#editModalBackdrop")) closeEditModal();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeEditModal();
      closeUserHistoryDrawer();
    }
  });

  $("#btnAddItemRow").addEventListener("click", () => {
    $("#editItemsContainer").appendChild(createEditItemRow({ so_luong: 1 }));
  });

  $("#editOrderForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const mode = $("#editMode").value || "order";
    const orderId = $("#editOrderId").value;
    const pendingUserId = $("#editPendingUserId").value;
    const sdt = $("#editSdt").value.trim();
    const dia_chi = $("#editDiaChi").value.trim();
    const rows = $$("#editItemsContainer .edit-item-row");
    const items = rows.map((row) => ({
      san_pham: row.querySelector(".item-sp").value.trim() || null,
      ma: row.querySelector(".item-ma").value.trim() || null,
      mau: row.querySelector(".item-mau").value.trim() || null,
      size: row.querySelector(".item-size").value.trim() || null,
      so_luong: parseInt(row.querySelector(".item-sl").value, 10) || 0,
    }));

    try {
      if (mode === "pending") {
        const res = await apiFetch(`/api/pending/${encodeURIComponent(pendingUserId)}`, {
          method: "PATCH",
          body: JSON.stringify({ items, sdt, dia_chi, promote_if_complete: true }),
        });
        closeEditModal();
        await refreshOrdersAndFeed();
        if (res.status === "PROMOTED" && res.order) {
          showToast(`Đã bổ sung đủ thông tin và tạo đơn ${res.order.order_id} (DRAFT).`, "success");
        } else {
          showToast(`Đã cập nhật phiên chờ của ${pendingUserId}.`, "info");
        }
      } else {
        await apiFetch(`/api/orders/${encodeURIComponent(orderId)}`, {
          method: "PATCH",
          body: JSON.stringify({ items, sdt, dia_chi }),
        });
        closeEditModal();
        await refreshOrdersAndFeed();
        showToast(`Đã cập nhật đơn ${orderId}.`, "success");
      }
    } catch (err) {
      const errBox = $("#editModalError");
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    }
  });

  $("#catalogSearch").addEventListener("input", (e) => {
    renderCatalog(e.target.value);
  });

  init();
})();
