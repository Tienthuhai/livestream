(() => {
  "use strict";

  const state = {
    feed: [],
    orders: [],
    pendingSessions: [],
    stats: { draft: 0, confirmed: 0, cancelled: 0, pending: 0 },
    cursor: 0,
    totalDemo: 0,
    catalog: [],
    catalogByMa: {},
    evaluation: null,
    intentFilter: "ALL",
    orderFilter: "ALL",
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

  function showToast(msg, type = "info") {
    const container = $("#toastContainer");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3800);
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
  function renderHighlightedText(rawText, entities) {
    const chars = Array.from(rawText || "");
    if (!entities || entities.length === 0) {
      return escapeHtml(rawText);
    }
    const sorted = [...entities].sort((a, b) => a.start - b.start || a.end - b.end);
    let html = "";
    let pos = 0;

    for (const ent of sorted) {
      const start = Math.max(0, Math.min(chars.length, ent.start));
      const end = Math.max(start, Math.min(chars.length, ent.end));
      if (start < pos) continue; // skip overlapping span if any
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

  function updateProgressUI() {
    const total = state.totalDemo || 0;
    const cursor = state.cursor || 0;
    $("#streamProgressText").textContent = `${cursor} / ${total}`;
    const pct = total > 0 ? Math.min(100, (cursor / total) * 100) : 0;
    $("#streamProgressFill").style.width = `${pct}%`;

    const finished = total > 0 && cursor >= total;
    $("#btnNextComment").disabled = finished;
    $("#btnRunAll").disabled = finished;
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
          ? "Chưa có bình luận nào được xử lý. Nhấn <strong>Next Comment</strong> hoặc <strong>Run All Remaining</strong> để mô phỏng livestream."
          : "Không có bình luận nào khớp bộ lọc intent đang chọn."
      }</div>`;
      return;
    }

    // Show newest comments at the top for live monitoring
    const itemsHtml = [...filtered]
      .reverse()
      .map((entry) => {
        const pred = entry.prediction;
        const meta = entry.metadata;
        const confPct = Math.round((meta.intent_confidence || 0) * 100);

        const itemChips = (pred.items || [])
          .map((it) => {
            const parts = [
              `${it.so_luong}x`,
              it.san_pham || "(chưa rõ SP)",
              it.mau ? `màu ${it.mau}` : null,
              it.size ? `size ${it.size}` : null,
              it.ma ? `[${it.ma}]` : null,
            ].filter(Boolean);
            return `<span class="summary-chip">${escapeHtml(parts.join(" · "))}</span>`;
          })
          .join("");

        const contactChips = [
          pred.sdt ? `<span class="summary-chip">SĐT: <strong>${escapeHtml(pred.sdt)}</strong></span>` : "",
          pred.dia_chi ? `<span class="summary-chip">ĐC: <strong>${escapeHtml(pred.dia_chi)}</strong></span>` : "",
          pred.thieu && pred.thieu.length > 0
            ? `<span class="summary-chip">Thiếu: <strong>${escapeHtml(pred.thieu.join(", "))}</strong></span>`
            : "",
        ].join("");

        const followupHtml = meta.suggested_question
          ? `<div class="followup-box">
              <span><strong>Gợi ý hỏi khách:</strong> ${escapeHtml(meta.suggested_question)}</span>
              <button type="button" class="btn btn-outline btn-sm copy-reply-btn" data-reply="${escapeHtml(meta.suggested_question)}">Copy</button>
            </div>`
          : "";

        const warningHtml = meta.warning
          ? `<div class="alert alert-warning">${escapeHtml(meta.warning)}</div>`
          : "";

        const draftBadge = meta.draft_order_id
          ? `<span class="cid-tag">${escapeHtml(meta.draft_order_id)}</span>`
          : "";

        const specJson = JSON.stringify(pred, null, 2);

        return `
          <article class="feed-item">
            <div class="feed-item-top">
              <div class="feed-meta-left">
                <span class="cid-tag">${escapeHtml(pred.comment_id)}</span>
                <span class="uid-tag">@${escapeHtml(pred.user_id)}</span>
                <span class="badge intent-${escapeHtml(pred.intent)}">${escapeHtml(pred.intent)}</span>
                <span class="conf-text">${confPct}%</span>
              </div>
              <div class="feed-meta-right">
                ${draftBadge}
                <span class="badge action-${escapeHtml(meta.order_action)}">${escapeHtml(meta.order_action)}</span>
              </div>
            </div>

            <div class="ner-highlighted-text">${renderHighlightedText(meta.raw_text, pred.entities)}</div>

            <div class="extracted-summary">
              ${itemChips}
              ${contactChips}
            </div>

            ${followupHtml}
            ${warningHtml}

            <details class="json-inspector">
              <summary>Xem JSON chuẩn 8 trường (Spec Output)</summary>
              <pre class="json-pre">${escapeHtml(specJson)}</pre>
            </details>
          </article>
        `;
      })
      .join("");

    container.innerHTML = itemsHtml;
  }

  function renderPending() {
    const container = $("#pendingList");
    $("#pendingCount").textContent = String(state.pendingSessions.length);

    if (state.pendingSessions.length === 0) {
      container.innerHTML = `<div class="empty-state compact">Không có phiên nào đang chờ khách bổ sung thông tin.</div>`;
      return;
    }

    container.innerHTML = state.pendingSessions
      .map((sess) => {
        const itemsText =
          (sess.items || [])
            .map((it) => `${it.so_luong}x ${it.san_pham || "?"} (${it.mau || "?"}, ${it.size || "?"})${it.ma ? ` [${it.ma}]` : ""}`)
            .join(" | ") || "Chưa có sản phẩm";

        return `
          <div class="pending-item">
            <div class="feed-item-top">
              <div class="feed-meta-left">
                <span class="uid-tag">@${escapeHtml(sess.user_id)}</span>
                <span class="badge badge-needs-info">NEEDS_INFO</span>
              </div>
              <span class="conf-text">Comments: ${escapeHtml((sess.source_comment_ids || []).join(", "))}</span>
            </div>
            <div class="extracted-summary">
              <span class="summary-chip">${escapeHtml(itemsText)}</span>
              ${sess.sdt ? `<span class="summary-chip">SĐT: ${escapeHtml(sess.sdt)}</span>` : ""}
              ${sess.dia_chi ? `<span class="summary-chip">ĐC: ${escapeHtml(sess.dia_chi)}</span>` : ""}
            </div>
            <div class="hint-text">Còn thiếu: <strong>${escapeHtml((sess.thieu || []).join(", "))}</strong></div>
            ${
              sess.suggested_question
                ? `<div class="followup-box">
                    <span>${escapeHtml(sess.suggested_question)}</span>
                    <button type="button" class="btn btn-outline btn-sm copy-reply-btn" data-reply="${escapeHtml(sess.suggested_question)}">Copy</button>
                  </div>`
                : ""
            }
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

    // Show DRAFT orders first, then newest first
    const ordered = [...filtered].sort((a, b) => {
      if (a.status === "DRAFT" && b.status !== "DRAFT") return -1;
      if (a.status !== "DRAFT" && b.status === "DRAFT") return 1;
      return b.order_id.localeCompare(a.order_id);
    });

    container.innerHTML = ordered
      .map((order) => {
        let estTotal = 0;
        let hasPrice = false;
        const rowsHtml = (order.items || [])
          .map((it) => {
            const cat = it.ma ? state.catalogByMa[it.ma] : null;
            let priceCell = "—";
            if (cat && typeof cat.gia === "number") {
              hasPrice = true;
              const lineTotal = cat.gia * it.so_luong;
              estTotal += lineTotal;
              priceCell = formatVnd(lineTotal);
            }
            return `
              <tr>
                <td>${escapeHtml(it.san_pham || "—")}</td>
                <td>${it.ma ? `<span class="sku-pill">${escapeHtml(it.ma)}</span>` : '<span class="conf-text">Chưa định danh</span>'}</td>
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
            ? `<span class="badge badge-duplicate">DUPLICATE</span>`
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
                <span class="order-id">${escapeHtml(order.order_id)}</span>
                <span class="uid-tag">@${escapeHtml(order.user_id)}</span>
                <span class="badge status-${escapeHtml(order.status)}">${escapeHtml(order.status)}</span>
                ${dupBadge}
              </div>
              <span class="conf-text">${hasPrice ? `Tạm tính: <strong>${formatVnd(estTotal)}</strong>` : ""}</span>
            </div>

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
              <span><strong>Nguồn:</strong> ${escapeHtml((order.source_comment_ids || []).join(", "))}</span>
            </div>

            <div class="order-actions">
              <details>
                <summary class="hint-text" style="cursor:pointer;">Lịch sử (${(order.history || []).length})</summary>
                <ul class="history-list">${historyHtml}</ul>
              </details>
              ${actionsHtml}
            </div>
          </article>
        `;
      })
      .join("");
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
      .map(
        (it) => `
        <tr>
          <td><span class="sku-pill">${escapeHtml(it.ma)}</span></td>
          <td><strong>${escapeHtml(it.ten)}</strong></td>
          <td>${escapeHtml(it.mau)}</td>
          <td>${escapeHtml(it.size)}</td>
          <td>${formatVnd(it.gia)}</td>
          <td>${it.ton_kho}</td>
        </tr>`
      )
      .join("");
  }

  // Modal helpers
  function createEditItemRow(item = {}) {
    const row = document.createElement("div");
    row.className = "edit-item-row";
    row.innerHTML = `
      <input type="text" class="item-sp" placeholder="Tên sản phẩm" value="${escapeHtml(item.san_pham || "")}" />
      <input type="text" class="item-ma" placeholder="Mã SKU" value="${escapeHtml(item.ma || "")}" />
      <input type="text" class="item-mau" placeholder="Màu" value="${escapeHtml(item.mau || "")}" />
      <input type="text" class="item-size" placeholder="Size" value="${escapeHtml(item.size || "")}" />
      <input type="number" class="item-sl" min="1" value="${item.so_luong || 1}" />
      <button type="button" class="btn btn-danger-outline btn-sm remove-row-btn" title="Xóa dòng">&times;</button>
    `;
    row.querySelector(".remove-row-btn").addEventListener("click", () => {
      row.remove();
    });
    return row;
  }

  function openEditModal(orderId) {
    const order = state.orders.find((o) => o.order_id === orderId);
    if (!order) return;
    $("#editOrderId").value = order.order_id;
    $("#editModalTitle").textContent = `Chỉnh sửa đơn ${order.order_id} (@${order.user_id})`;
    $("#editSdt").value = order.sdt || "";
    $("#editDiaChi").value = order.dia_chi || "";
    $("#editModalError").classList.add("hidden");

    const container = $("#editItemsContainer");
    container.innerHTML = "";
    (order.items || []).forEach((it) => container.appendChild(createEditItemRow(it)));

    $("#editModalBackdrop").classList.remove("hidden");
  }

  function closeEditModal() {
    $("#editModalBackdrop").classList.add("hidden");
  }

  // Refresh state from backend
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
  }

  async function init() {
    try {
      const [catResp, evalResp] = await Promise.all([
        apiFetch("/api/catalog"),
        apiFetch("/api/evaluation").catch(() => null),
      ]);
      state.catalog = catResp.items || [];
      state.catalogByMa = {};
      for (const it of state.catalog) {
        state.catalogByMa[it.ma] = it;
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
  $$(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".nav-tab").forEach((b) => b.classList.remove("active"));
      $$(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      const target = btn.dataset.tab;
      $(`#tab-${target}`).classList.add("active");
    });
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

  $("#btnNextComment").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/stream/next", { method: "POST" });
      await refreshOrdersAndFeed();
      if (res.done) {
        showToast("Đã xử lý hết danh sách bình luận demo.", "info");
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#btnRunAll").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/stream/run", { method: "POST" });
      await refreshOrdersAndFeed();
      showToast(`Đã xử lý ${res.processed} bình luận còn lại.`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#btnResetStream").addEventListener("click", async () => {
    try {
      await apiFetch("/api/stream/reset", { method: "POST" });
      await refreshOrdersAndFeed();
      showToast("Đã reset toàn bộ livestream & đơn hàng.", "info");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#analyzeForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const userId = $("#inputUserId").value.trim();
    const content = $("#inputContent").value.trim();
    if (!userId || !content) return;
    try {
      await apiFetch("/api/analyze", {
        method: "POST",
        body: JSON.stringify({ user_id: userId, content }),
      });
      $("#inputContent").value = "";
      await refreshOrdersAndFeed();
    } catch (err) {
      showToast(`Lỗi phân tích: ${err.message}`, "error");
    }
  });

  $$(".preset-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      $("#inputUserId").value = chip.dataset.user || "u_demo";
      $("#inputContent").value = chip.dataset.text || "";
      $("#inputContent").focus();
    });
  });

  // Delegated click handlers for copy, edit, confirm, cancel
  document.addEventListener("click", async (e) => {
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

    const confirmBtn = e.target.closest(".confirm-order-btn");
    if (confirmBtn) {
      const orderId = confirmBtn.dataset.orderId;
      try {
        await apiFetch(`/api/orders/${encodeURIComponent(orderId)}/confirm`, { method: "POST" });
        await refreshOrdersAndFeed();
        showToast(`Đã xác nhận chốt đơn ${orderId} (CONFIRMED).`, "success");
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

  // Modal events
  $("#btnCloseModal").addEventListener("click", closeEditModal);
  $("#btnCancelModal").addEventListener("click", closeEditModal);
  $("#btnAddItemRow").addEventListener("click", () => {
    $("#editItemsContainer").appendChild(createEditItemRow({ so_luong: 1 }));
  });

  $("#editOrderForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const orderId = $("#editOrderId").value;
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
      await apiFetch(`/api/orders/${encodeURIComponent(orderId)}`, {
        method: "PATCH",
        body: JSON.stringify({ items, sdt, dia_chi }),
      });
      closeEditModal();
      await refreshOrdersAndFeed();
      showToast(`Đã cập nhật đơn ${orderId}.`, "success");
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
