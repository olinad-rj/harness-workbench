// Delegated UI actions. Markup declares intent with data-* attributes:
//   data-action="fn" + data-args='[...]'        click calls fn(...args)
//   data-pass-event                              the event is passed first
//   data-stop                                    clicks inside are ignored by row actions
//   data-change-action="fn"                      change calls fn(...args, checked)
//   data-key-activate                            Enter/Space clicks the element
//   data-enter-action="fn"                       Enter calls fn(...args)

function callAction(name, args) {
  const fn = window[name];
  if (typeof fn === "function") return fn(...args);
}

function actionArgs(el) {
  return el.dataset.args ? JSON.parse(el.dataset.args) : [];
}

document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-action]");
  if (!el) return;
  if (e.target.closest("[data-stop]") && !el.closest("[data-stop]")) return;
  const args = actionArgs(el);
  if ("passEvent" in el.dataset) args.unshift(e);
  callAction(el.dataset.action, args);
});

document.addEventListener("change", (e) => {
  const el = e.target.closest("[data-change-action]");
  if (el) callAction(el.dataset.changeAction, [...actionArgs(el), e.target.checked]);
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    const openModalEl = document.querySelector(".modal-overlay.open");
    if (openModalEl) {
      e.preventDefault();
      closeModal(openModalEl.id);
      return;
    }
  }
  if (e.target.matches("[data-key-activate]") && (e.key === "Enter" || e.key === " ")) {
    e.preventDefault();
    e.target.click();
    return;
  }
  if (e.key === "Enter" && e.target.matches("[data-enter-action]")) {
    callAction(e.target.dataset.enterAction, actionArgs(e.target));
  }
});

    function handleBackdrop(e, id) {
      if (e.target.id === id) closeModal(id);
    }

    function setConsole(msg, type = "normal") {
      const consoleEl = document.getElementById("bottomConsole");
      const text = document.getElementById("statusMsg");
      const time = document.getElementById("statusTime");
      consoleEl.className = "bottom-console";
      if (type === "ok") consoleEl.classList.add("is-ok");
      if (type === "err") consoleEl.classList.add("is-err");
      text.innerText = msg;
      time.innerText = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    }

    function copyToClipboard(text, label = "Texto") {
      if (!text) return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => {
          setConsole(`Copiado para o clipboard: ${label} (${text})`, "ok");
        }).catch(() => {
          fallbackCopy(text, label);
        });
      } else {
        fallbackCopy(text, label);
      }
    }

    function fallbackCopy(text, label) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
        setConsole(`Copiado para o clipboard: ${label} (${text})`, "ok");
      } catch (e) {
        setConsole(`Falha ao copiar ${label}`, "err");
      }
      document.body.removeChild(ta);
    }

    // Cache persistente dos status de teste de cada modelo (latência, ok, err)
    const testResultsCache = {};
    const lastCheckboxRenderKey = {};
    let lastSuperOrderKey = null;
    let lastTokenHtml = "";
    let lastChainKey = null;
    let currentSuperChain = [];

    // Mapeamento de cores oficiais dos provedores
    const PROVIDER_COLORS = {
      nvidia: "#76B900",     // NVIDIA green
      openrouter: "#8C8EFF", // OpenRouter indigo (ink)
      hermes: "#F59E0B",     // Nous Hermes amber
      opencode: "#A78BFA",   // OpenCode violet (ink)
      deepai: "#22D3EE"      // DeepAI Code cyan
    };

    function renderSuperOrderList(chain, force = false) {
      currentSuperChain = chain || [];
      const container = document.getElementById("superOrderList");
      if (!container) return;
      if (!force && container.querySelector(".dragging")) return;
      const orderKey = currentSuperChain.map(i => `${i.key}:${i.name}:${i.ctx}`).join("|");
      if (!force && orderKey === lastSuperOrderKey) return;
      lastSuperOrderKey = orderKey;
      const prevScroll = container.scrollTop;
      container.innerHTML = "";

      if (currentSuperChain.length === 0) {
        const empty = document.createElement("div");
        empty.className = "super-quadrant-empty";
        empty.innerText = "Nenhum modelo ativo no momento. Ative pelo menos um provedor e selecione seus modelos nas opções para compor o Super Fallback.";
        container.appendChild(empty);
        return;
      }

      currentSuperChain.forEach((item, index) => {
        const row = document.createElement("div");
        row.className = "super-order-item";
        row.draggable = true;
        row.dataset.index = index;
        row.dataset.key = item.key;

        const handle = document.createElement("div");
        handle.className = "drag-handle";
        handle.innerHTML = "&#9776;";
        handle.title = "Arraste para reposicionar este modelo";

        const rank = document.createElement("div");
        rank.className = "order-rank";
        rank.innerText = `${index + 1}º`;

        const pill = document.createElement("span");
        const provClean = (item.provider || "nvidia").toLowerCase();
        pill.className = `prov-pill ${provClean}`;
        pill.innerText = provClean === "openrouter" ? "ROUTER" : provClean.toUpperCase();

        const nameEl = document.createElement("div");
        nameEl.className = "order-name";
        const ctxLabel = item.ctx >= 1000000 ? `${Math.round(item.ctx / 1000000)}M` : `${Math.round(item.ctx / 1024)}k`;
        nameEl.innerHTML = `${item.name} <span class="order-ctx-tag">${ctxLabel}</span>`;

        const arrows = document.createElement("div");
        arrows.className = "order-arrows";

        const btnUp = document.createElement("button");
        btnUp.className = "btn-reorder";
        btnUp.innerHTML = "&#9650;";
        btnUp.title = "Subir prioridade";
        btnUp.disabled = index === 0;
        btnUp.onclick = (e) => { e.stopPropagation(); moveSuperItem(index, -1); };

        const btnDown = document.createElement("button");
        btnDown.className = "btn-reorder";
        btnDown.innerHTML = "&#9660;";
        btnDown.title = "Descer prioridade";
        btnDown.disabled = index === currentSuperChain.length - 1;
        btnDown.onclick = (e) => { e.stopPropagation(); moveSuperItem(index, 1); };

        arrows.appendChild(btnUp);
        arrows.appendChild(btnDown);

        row.appendChild(handle);
        row.appendChild(rank);
        row.appendChild(pill);
        row.appendChild(nameEl);
        row.appendChild(arrows);

        row.addEventListener("dragstart", (e) => {
          row.classList.add("dragging");
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData("text/plain", index);
        });

        row.addEventListener("dragend", () => {
          row.classList.remove("dragging");
          document.querySelectorAll(".super-order-item").forEach(el => el.classList.remove("drag-over"));
        });

        row.addEventListener("dragover", (e) => {
          e.preventDefault();
          e.dataTransfer.dropEffect = "move";
          row.classList.add("drag-over");
        });

        row.addEventListener("dragleave", () => {
          row.classList.remove("drag-over");
        });

        row.addEventListener("drop", async (e) => {
          e.preventDefault();
          row.classList.remove("drag-over");
          const fromIndex = parseInt(e.dataTransfer.getData("text/plain"), 10);
          const toIndex = index;
          if (fromIndex !== toIndex && !isNaN(fromIndex)) {
            await reorderSuperChain(fromIndex, toIndex);
          }
        });

        container.appendChild(row);
      });
      container.scrollTop = prevScroll;
    }

    async function moveSuperItem(fromIndex, direction) {
      const toIndex = fromIndex + direction;
      if (toIndex < 0 || toIndex >= currentSuperChain.length) return;
      await reorderSuperChain(fromIndex, toIndex);
    }

    async function reorderSuperChain(fromIndex, toIndex) {
      const item = currentSuperChain.splice(fromIndex, 1)[0];
      currentSuperChain.splice(toIndex, 0, item);
      renderSuperOrderList(currentSuperChain, true);

      const keysOrder = currentSuperChain.map(i => i.key);
      const firstShort = currentSuperChain[0] ? currentSuperChain[0].name.split(' ')[0] : '';
      setConsole(`Definindo prioridade: 1º ${firstShort}...`, "normal");
      const res = await window.pywebview.api.set_super_fallback_order(keysOrder);
      if (res && res.success) {
        setConsole(`Prioridade do Super Fallback atualizada!`, "ok");
        refreshState();
      } else {
        setConsole(`Erro ao salvar ordem: ${res ? res.message : 'desconhecido'}`, "err");
      }
    }

    async function addManualModel(provider) {
      const inputs = { nvidia: "manualIdNvidia", openrouter: "manualIdOpenRouter" };
      const input = document.getElementById(inputs[provider]);
      const modelId = input ? input.value.trim() : "";
      if (!modelId) {
        setConsole("Digite o ID do modelo.", "err");
        return;
      }
      const res = await window.pywebview.api.add_manual_model(provider, modelId, "");
      setConsole(res.message, res.success ? "ok" : "err");
      if (res.success) input.value = "";
      refreshState();
    }

    function renderCheckboxes(containerId, provider, catalogItems, selectedIds) {
      const cont = document.getElementById(containerId);
      if (!cont) return;
      const items = catalogItems || [];
      const renderKey = items.map(i => {
        const c = testResultsCache[`${provider}:${i.id}`];
        return `${i.id}:${i.name}:${selectedIds.includes(i.id) ? 1 : 0}:${i.custom ? 1 : 0}:${i.discovered ? 1 : 0}:${c ? c.className + ':' + c.text : ''}`;
      }).join("|");
      if (lastCheckboxRenderKey[containerId] === renderKey) return;
      lastCheckboxRenderKey[containerId] = renderKey;
      const prevScroll = cont.scrollTop;
      cont.innerHTML = "";
      items.forEach(item => {
        const row = document.createElement("div");
        row.className = "model-item";
        const pubId = item.id.startsWith(provider + "/") ? item.id : `${provider}/${item.id}`;
        
        const left = document.createElement("div");
        left.className = "model-left";
        left.title = `ID na API: ${pubId}`;

        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.className = "model-checkbox";
        chk.checked = selectedIds.includes(item.id);
        chk.onchange = async () => {
          setConsole(`Atualizando ${item.name}...`, "normal");
          const res = await window.pywebview.api.toggle_model(provider, item.id, chk.checked);
          if (res && res.success === false) {
            chk.checked = !chk.checked;
            setConsole(`Erro ao atualizar ${item.name}: ${res.message || "falha"}`, "err");
          } else {
            setConsole(`Modelo ${chk.checked ? 'incluído' : 'removido'}.`, "ok");
          }
          refreshState();
        };

        const lbl = document.createElement("span");
        lbl.className = "model-label";
        lbl.innerText = item.discovered ? `${item.name} [NOVO]` : item.name;
        lbl.onclick = () => { chk.checked = !chk.checked; chk.onchange(); };

        left.appendChild(chk);
        left.appendChild(lbl);

        const rightWrap = document.createElement("div");
        rightWrap.style.display = "flex";
        rightWrap.style.alignItems = "center";
        rightWrap.style.gap = "4px";

        if (item.custom) {
          const del = document.createElement("span");
          del.className = "model-badge";
          del.style.cursor = "pointer";
          del.title = "Remover modelo adicionado manualmente";
          del.innerText = "Remover";
          del.onclick = async (e) => {
            e.stopPropagation();
            const res = await window.pywebview.api.remove_manual_model(provider, item.id);
            setConsole(res.message, res.success ? "ok" : "err");
            refreshState();
          };
          rightWrap.appendChild(del);
        }

        const copyBtn = document.createElement("span");
        copyBtn.className = "model-badge";
        copyBtn.style.cursor = "pointer";
        copyBtn.title = `Copiar ID puro: ${pubId}`;
        copyBtn.innerText = "ID";
        copyBtn.onclick = (e) => {
          e.stopPropagation();
          copyToClipboard(pubId, item.name);
        };

        const badgeKey = `${provider}:${item.id}`;
        const badge = document.createElement("span");
        badge.className = "model-badge";
        badge.id = "badge-" + btoa(badgeKey).replace(/=/g, '');
        badge.style.cursor = "pointer";

        const cached = testResultsCache[badgeKey];
        if (cached) {
          badge.className = cached.className;
          badge.innerText = cached.text;
          if (cached.title) badge.title = cached.title;
        } else {
          badge.innerText = "Testar";
        }

        badge.onclick = async (e) => {
          e.stopPropagation();
          badge.className = "model-badge testing";
          badge.innerText = "testando...";
          testResultsCache[badgeKey] = { className: "model-badge testing", text: "testando..." };
          
          const res = await window.pywebview.api.test_single_model(provider, item.id);
          if (res.success) {
            const okText = `OK (${res.latency}s)`;
            badge.className = "model-badge ok";
            badge.innerText = okText;
            badge.title = `Respondido com sucesso em ${res.latency}s`;
            testResultsCache[badgeKey] = { className: "model-badge ok", text: okText, latency: parseFloat(res.latency), title: badge.title };
            setConsole(`Modelo [${pubId}] respondeu OK em ${res.latency}s`, "ok");
          } else {
            const errMsg = res.error || 'Erro desconhecido';
            let badgeText = "Falha";
            if (errMsg.includes("429") || errMsg.toLowerCase().includes("rate limit")) {
              badgeText = "Limite (429)";
            } else if (errMsg.includes("401") || errMsg.toLowerCase().includes("auth")) {
              badgeText = "Auth (401)";
            }
            badge.className = "model-badge err";
            badge.innerText = badgeText;
            badge.title = errMsg;
            testResultsCache[badgeKey] = { className: "model-badge err", text: badgeText, title: errMsg };
            setConsole(`Falha em ${pubId}: ${errMsg}`, "err");
          }
          refreshVisualizations();
        };

        rightWrap.appendChild(copyBtn);
        rightWrap.appendChild(badge);
        row.appendChild(left);
        row.appendChild(rightWrap);
        cont.appendChild(row);
      });
      cont.scrollTop = prevScroll;
    }

    async function testProviderBatch(provider) {
      setConsole(`Iniciando bateria de testes para ${provider}...`, "normal");
      const state = await window.pywebview.api.get_state();
      const list = (state.catalog || {})[provider] || [];
      for (const item of list) {
        const badgeKey = `${provider}:${item.id}`;
        const badge = document.getElementById("badge-" + btoa(badgeKey).replace(/=/g, ''));
        if (badge) {
          badge.className = "model-badge testing";
          badge.innerText = "testando...";
          testResultsCache[badgeKey] = { className: "model-badge testing", text: "testando..." };
          const res = await window.pywebview.api.test_single_model(provider, item.id);
          if (res.success) {
            const okText = `OK (${res.latency}s)`;
            badge.className = "model-badge ok";
            badge.innerText = okText;
            testResultsCache[badgeKey] = { className: "model-badge ok", text: okText, latency: parseFloat(res.latency) };
          } else {
            const errMsg = res.error || 'Erro desconhecido';
            let badgeText = "Falha";
            if (errMsg.includes("429") || errMsg.toLowerCase().includes("rate limit")) {
              badgeText = "Limite (429)";
            } else if (errMsg.includes("401") || errMsg.toLowerCase().includes("auth")) {
              badgeText = "Auth (401)";
            }
            badge.className = "model-badge err";
            badge.innerText = badgeText;
            badge.title = errMsg;
            testResultsCache[badgeKey] = { className: "model-badge err", text: badgeText, title: errMsg };
          }
        }
      }
      setConsole(`Bateria de testes em ${provider} concluída.`, "ok");
      refreshVisualizations();
    }

    /* ==========================================================================
       DATA VISUALIZATIONS RENDERER (OpenCodeX Telemetry & Latencies)
       ========================================================================== */

    let lastKnownState = null;
    let currentSortColumn = "total";
    let currentSortAsc = false;

    function setTableSort(col) {
      if (currentSortColumn === col) {
        currentSortAsc = !currentSortAsc;
      } else {
        currentSortColumn = col;
        currentSortAsc = (col === "name" || col === "provider" || col === "latency");
      }
      refreshVisualizations();
    }

    function formatTokens(val) {
      if (!val || val === 0) return "0";
      if (val >= 1000000) return (val / 1000000).toFixed(2) + "M";
      if (val >= 1000) return (val / 1000).toFixed(1) + "k";
      return Number(val).toLocaleString();
    }

    function renderDataVisualizations(state) {
      lastKnownState = state;
      const tokenContainer = document.getElementById("tokenChartContainer");
      if (!tokenContainer) return;

      const usage = state.usage || {};
      const totalTokens = usage.total_tokens || 0;
      const totalInput = usage.total_input_tokens || 0;
      const totalOutput = usage.total_output_tokens || 0;
      const totalReqs = usage.total_requests || 0;
      const estSavingsUsd = totalTokens > 0 ? ((totalTokens / 1000000) * 3.0).toFixed(2) : "0.00";

      const lblTokens = document.getElementById("lblTotalTokens");
      if (lblTokens) {
        lblTokens.innerText = formatTokens(totalTokens);
      }

      const byModel = usage.by_model || {};
      const activeChain = state.superChain || [];

      // Agrupa modelos da cascata + modelos com histórico de consumo
      const modelMap = {};
      activeChain.forEach(m => {
        const clean = (m.model || "").replace(/^(nvidia|openrouter|hermes|opencode|nous)\//, "");
        const prov = (m.provider || "nvidia").toLowerCase();
        const testKey = `${prov}:${m.model}`;
        let latSec = null;
        if (testResultsCache[testKey] && testResultsCache[testKey].latency) {
          latSec = testResultsCache[testKey].latency;
        }

        modelMap[clean] = {
          model: clean,
          name: m.name || clean,
          provider: prov,
          total: 0,
          input: 0,
          output: 0,
          requests: 0,
          latency: latSec
        };
      });

      Object.keys(byModel).forEach(k => {
        if (["ok", "fail", "empty", "truncated", "test"].includes(k.toLowerCase())) return;
        const item = byModel[k] || {};
        const prov = (item.provider || "nvidia").toLowerCase();
        const testKey = `${prov}:${k}`;
        let latSec = null;
        if (testResultsCache[testKey] && testResultsCache[testKey].latency) {
          latSec = testResultsCache[testKey].latency;
        }

        if (!modelMap[k]) {
          modelMap[k] = {
            model: k,
            name: k,
            provider: prov,
            total: item.total || 0,
            input: item.input || 0,
            output: item.output || 0,
            requests: item.requests || 0,
            latency: latSec
          };
        } else {
          modelMap[k].total = item.total || 0;
          modelMap[k].input = item.input || 0;
          modelMap[k].output = item.output || 0;
          modelMap[k].requests = item.requests || 0;
          if (item.provider) modelMap[k].provider = item.provider.toLowerCase();
          if (latSec !== null) modelMap[k].latency = latSec;
        }
      });

      const rows = Object.values(modelMap);

      // Sort rows based on currentSortColumn
      rows.sort((a, b) => {
        let valA, valB;
        if (currentSortColumn === "name") {
          valA = (a.name || a.model).toLowerCase();
          valB = (b.name || b.model).toLowerCase();
          return currentSortAsc ? valA.localeCompare(valB) : valB.localeCompare(valA);
        } else if (currentSortColumn === "provider") {
          valA = (a.provider || "").toLowerCase();
          valB = (b.provider || "").toLowerCase();
          return currentSortAsc ? valA.localeCompare(valB) : valB.localeCompare(valA);
        } else if (currentSortColumn === "latency") {
          valA = a.latency !== null ? a.latency : 999999;
          valB = b.latency !== null ? b.latency : 999999;
        } else if (currentSortColumn === "input") {
          valA = a.input || 0;
          valB = b.input || 0;
        } else if (currentSortColumn === "output") {
          valA = a.output || 0;
          valB = b.output || 0;
        } else if (currentSortColumn === "reqs") {
          valA = a.requests || 0;
          valB = b.requests || 0;
        } else if (currentSortColumn === "share") {
          valA = a.total || 0;
          valB = b.total || 0;
        } else { // default "total"
          valA = a.total || 0;
          valB = b.total || 0;
        }
        return currentSortAsc ? (valA - valB) : (valB - valA);
      });

      const sortIndicator = (col) => {
        if (currentSortColumn !== col) return '<span class="sort-arrow">↕</span>';
        return currentSortAsc ? '<span class="sort-arrow active">↑</span>' : '<span class="sort-arrow active">↓</span>';
      };

      let html = `
        <div class="usage-cards-grid">
          <div class="usage-stat-card">
            <span class="usage-stat-label">Total Tokens</span>
            <span class="usage-stat-val highlight">${formatTokens(totalTokens)}</span>
            <span class="usage-stat-sub">${totalTokens.toLocaleString()} tokens</span>
          </div>
          <div class="usage-stat-card">
            <span class="usage-stat-label">Input / Prompt</span>
            <span class="usage-stat-val">${formatTokens(totalInput)}</span>
            <span class="usage-stat-sub">${totalTokens > 0 ? Math.round((totalInput / totalTokens) * 100) : 0}% ratio</span>
          </div>
          <div class="usage-stat-card">
            <span class="usage-stat-label">Output / Gen</span>
            <span class="usage-stat-val">${formatTokens(totalOutput)}</span>
            <span class="usage-stat-sub">${totalTokens > 0 ? Math.round((totalOutput / totalTokens) * 100) : 0}% ratio</span>
          </div>
          <div class="usage-stat-card">
            <span class="usage-stat-label">Requests</span>
            <span class="usage-stat-val">${totalReqs}</span>
            <span class="usage-stat-sub">measured calls</span>
          </div>
          <div class="usage-stat-card">
            <span class="usage-stat-label">Est. Savings</span>
            <span class="usage-stat-val" style="color:var(--green)">$${estSavingsUsd}</span>
            <span class="usage-stat-sub">100% Free fallback</span>
          </div>
        </div>

        <div class="ocx-tbl-wrap">
          <table class="ocx-tbl">
            <thead>
              <tr>
                <th class="sortable" data-action="setTableSort" data-args='["name"]'>Model ${sortIndicator('name')}</th>
                <th class="sortable" data-action="setTableSort" data-args='["provider"]'>Provider ${sortIndicator('provider')}</th>
                <th class="sortable num" data-action="setTableSort" data-args='["latency"]'>Latency ${sortIndicator('latency')}</th>
                <th class="sortable" data-action="setTableSort" data-args='["share"]'>Share ${sortIndicator('share')}</th>
                <th class="sortable num" data-action="setTableSort" data-args='["input"]'>Input ${sortIndicator('input')}</th>
                <th class="sortable num" data-action="setTableSort" data-args='["output"]'>Output ${sortIndicator('output')}</th>
                <th class="sortable num" data-action="setTableSort" data-args='["total"]'>Total Tokens ${sortIndicator('total')}</th>
                <th class="sortable num" data-action="setTableSort" data-args='["reqs"]'>Reqs ${sortIndicator('reqs')}</th>
              </tr>
            </thead>
            <tbody>
      `;

      if (rows.length === 0) {
        html += `
          <tr>
            <td colspan="8" style="text-align:center; padding: 20px; color: var(--text-faint);">
              Nenhum modelo ativo na cadeia de fallback.
            </td>
          </tr>
        `;
      } else {
        rows.forEach(r => {
          const prov = (r.provider || "nvidia").toLowerCase();
          const sharePct = totalTokens > 0 ? Math.round((r.total / totalTokens) * 100) : 0;
          const provColor = PROVIDER_COLORS[prov] || "#9A9A9A";
          const shortName = (r.name || r.model || "").replace(/^(nvidia|openrouter|hermes|opencode|nous|deepai)\//, "");
          
          let latDisplay = `<span style="color:var(--text-faint); font-size:11px;">--</span>`;
          if (r.latency !== null) {
            const ms = Math.round(r.latency * 1000);
            const latColor = ms < 600 ? "var(--green)" : (ms < 1200 ? "var(--amber)" : "var(--red)");
            latDisplay = `<span class="lat-pill" style="color:${latColor};">${ms} ms</span>`;
          }

          html += `
            <tr>
              <td>
                <div class="ocx-model-cell">
                  <span class="legend-swatch ${prov}"></span>
                  <span class="mono" style="font-size:12px; font-weight:500;" title="${r.model}">${shortName}</span>
                </div>
              </td>
              <td>
                <span class="ocx-provider-tag ${prov}">${prov}</span>
              </td>
              <td class="num">
                ${latDisplay}
              </td>
              <td>
                <span class="ocx-share-bar"><span class="ocx-share-fill" style="width:${sharePct}%; background:${provColor};"></span></span>
                <span class="mono" style="font-size:11px; color:var(--text-muted);">${sharePct}%</span>
              </td>
              <td class="num">${formatTokens(r.input)}</td>
              <td class="num">${formatTokens(r.output)}</td>
              <td class="num" style="font-weight:600; color:${r.total > 0 ? '#FFFFFF' : 'var(--text-muted)'};">${formatTokens(r.total)}</td>
              <td class="num" style="color:var(--text-muted);">${r.requests}</td>
            </tr>
          `;
        });
      }

      html += `
            </tbody>
          </table>
        </div>
      `;

      if (html !== lastTokenHtml) {
        tokenContainer.innerHTML = html;
        lastTokenHtml = html;
      }
    }

    function refreshVisualizations() {
      if (lastKnownState) {
        renderDataVisualizations(lastKnownState);
      }
    }

    async function runBenchmarkTest() {
      const btn = document.getElementById("btnRunBenchmark");
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span style="opacity:0.7">Testing...</span>`;
      }
      setConsole("Executando benchmark de latência nos modelos da cascata...", "normal");
      try {
        const res = await window.pywebview.api.run_benchmark();
        if (res && res.success && Array.isArray(res.results)) {
          res.results.forEach(item => {
            testResultsCache[item.key] = {
              latency: item.latency,
              success: item.success,
              error: item.error
            };
          });
          setConsole(`Benchmark concluído: ${res.results.length} modelos testados.`, "ok");
          if (lastKnownState) {
            renderDataVisualizations(lastKnownState);
          }
        } else {
          setConsole("Falha no benchmark: " + (res ? res.message : "erro"), "err");
        }
      } catch (err) {
        setConsole("Erro ao rodar benchmark: " + err, "err");
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="width:11px;height:11px;display:inline-block;vertical-align:middle;margin-right:2px;"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"></polygon></svg><span>Testar latência</span>`;
        }
      }
    }

    async function resetUsageCounters() {
      if (!confirm("Deseja zerar os contadores de consumo de tokens?")) return;
      setConsole("Zerando telemetria de tokens...", "normal");
      const res = await window.pywebview.api.reset_usage();
      if (res && res.success) {
        setConsole("Contadores de tokens zerados.", "ok");
        refreshState();
      } else {
        setConsole("Erro ao zerar contadores.", "err");
      }
    }

    /* ==========================================================================
       PROVIDER SWITCHES & ACTIONS
       ========================================================================== */

    async function toggleProviderSwitch(prov, isChecked) {
      if (prov === "opencode") {
        const sw = document.getElementById("switchOpenCode");
        if (sw) sw.checked = false;
        setConsole("OAuth do OpenCode está indisponível no momento.", "err");
        return;
      }
      if (isChecked) {
        const state = await window.pywebview.api.get_state();
        const pData = (state.providers || {})[prov] || {};
        if (!pData.hasKey) {
          const swMap = {
            'nvidia': 'switchNvidia',
            'openrouter': 'switchOpenRouter',
            'hermes': 'switchHermes',
            'opencode': 'switchOpenCode',
            'deepai': 'switchDeepAI'
          };
          const sw = document.getElementById(swMap[prov]);
          if (sw) sw.checked = false;
          setConsole(`Insira a chave/token do ${prov} antes de ativá-lo!`, "err");
          const modalMap = { 'nvidia': 'modalNvidia', 'openrouter': 'modalOpenRouter', 'hermes': 'modalHermes', 'opencode': 'modalOpenCode', 'deepai': 'modalDeepAI' };
          if (modalMap[prov]) openModal(modalMap[prov]);
          return;
        }
      }
      setConsole(`${isChecked ? 'Ativando' : 'Desativando'} ${prov}...`, "normal");
      const res = await window.pywebview.api.toggle_provider(prov, isChecked);
      if (res.success) {
        setConsole(res.message, "ok");
        refreshState();
      } else {
        setConsole("Erro: " + res.message, "err");
      }
    }

    async function toggleSuperSwitch(isChecked) {
      setConsole(`${isChecked ? 'Ativando' : 'Desativando'} Super Fallback...`, "normal");
      const res = await window.pywebview.api.toggle_super_fallback(isChecked);
      if (res.success) {
        setConsole(res.message, "ok");
        refreshState();
      } else {
        setConsole("Erro: " + res.message, "err");
      }
    }

    async function toggleMultiAgentsSwitch(isChecked) {
      setConsole(`${isChecked ? 'Ativando' : 'Desativando'} Motor multiagente (MCP)...`, "normal");
      const res = await window.pywebview.api.toggle_multi_agents(isChecked);
      if (res && res.success) {
        setConsole(res.message, isChecked ? "ok" : "normal");
        refreshState();
      } else {
        setConsole("Erro ao alternar Multi-Agents: " + (res ? res.message : "desconhecido"), "err");
      }
    }

    async function togglePcControlSwitch(isChecked) {
      setConsole(`${isChecked ? 'Ativando' : 'Desativando'} Controle do PC (MCP)...`, "normal");
      const res = await window.pywebview.api.toggle_pc_control(isChecked);
      if (res && res.success) {
        setConsole(res.message, isChecked ? "ok" : "normal");
        refreshState();
      } else {
        setConsole("Erro ao alternar Controle do PC: " + (res ? res.message : "desconhecido"), "err");
      }
    }

    async function detectOpenCodeCredentials() {
      setConsole("Detectando instalação e credenciais locais do OpenCode...", "normal");
      const res = await window.pywebview.api.detect_opencode();
      if (res && res.success) {
        setConsole(res.message, "ok");
        refreshState();
      } else {
        setConsole("Falha: " + (res ? res.message : "desconhecido"), "err");
      }
    }

    async function syncOpenCodeLiveModels() {
      setConsole("Consultando API Zen do OpenCode para atualizar catálogo...", "normal");
      const res = await window.pywebview.api.refresh_opencode_models();
      if (res && res.success) {
        setConsole(`OpenCode Zen sincronizado: ${res.count} modelos gratuitos encontrados!`, "ok");
        refreshState();
      } else {
        setConsole("Erro ao sincronizar modelos: " + (res ? res.message : "falha"), "err");
      }
    }

    async function syncWithCodex() {
      setConsole("Sincronizando Codex e Harness...", "normal");
      const res = await window.pywebview.api.sync_codex();
      if (res.success) {
        setConsole(res.message, "ok");
        refreshState();
      } else {
        setConsole("Erro: " + res.message, "err");
      }
    }

    async function syncWithDSH() {
      setConsole("Injetando Multi-Agentes e modelos 1M no DeepSeek Harness...", "normal");
      const res = await window.pywebview.api.sync_deepseek_harness();
      if (res && res.success) {
        setConsole(res.message, "ok");
        refreshState();
      } else {
        setConsole("Erro: " + (res ? res.message : "falha"), "err");
      }
    }

    async function restoreCodexNative() {
      if (!confirm("Deseja restaurar as configurações do Codex ao padrão original?")) return;
      setConsole("Restaurando Codex nativo...", "normal");
      const res = await window.pywebview.api.restore_codex();
      if (res.success) {
        setConsole("Codex restaurado ao original.", "ok");
        refreshState();
      } else {
        setConsole("Erro: " + res.message, "err");
      }
    }

    let isModalOpen = false;

    function openModal(id) {
      isModalOpen = true;
      document.getElementById(id).classList.add('open');
    }
    function closeModal(id) {
      isModalOpen = false;
      document.getElementById(id).classList.remove('open');
    }

    let isRefreshing = false;
    function renderChainStrip(chain) {
      const strip = document.getElementById("chainStrip");
      if (!strip) return;
      const key = chain.slice(0, 5).map(t => t.provider + ":" + t.name).join("|") + "#" + chain.length;
      if (key === lastChainKey) return;
      lastChainKey = key;
      const names = { nvidia: "NVIDIA", openrouter: "OpenRouter", hermes: "Hermes", opencode: "OpenCode", deepai: "DeepAI" };
      strip.textContent = "";
      chain.slice(0, 5).forEach((t, i) => {
        const chip = document.createElement("span");
        chip.className = "chain-chip prov-" + t.provider;
        const num = document.createElement("b");
        num.textContent = String(i + 1);
        chip.append(num, document.createTextNode(names[t.provider] || t.provider));
        strip.append(chip);
      });
      if (chain.length > 5) {
        const more = document.createElement("span");
        more.className = "chain-more";
        more.textContent = "+" + (chain.length - 5);
        strip.append(more);
      }
    }

    async function refreshState() {
      if (isRefreshing) return;
      if (!window.pywebview || !window.pywebview.api) {
        setTimeout(refreshState, 200);
        return;
      }
      isRefreshing = true;
      try {
        const state = await window.pywebview.api.get_state();
        const catalog = state.catalog || {};
        
        // 1. NVIDIA
        const nv = state.providers.nvidia || {};
        const swNv = document.getElementById("switchNvidia");
        const iNv = document.getElementById("inputNvidia");
        const nvSelected = nv.selectedModels || [];
        swNv.checked = Boolean(nv.enabled && nv.hasKey);
        iNv.placeholder = nv.hasKey ? "Chave salva; cole outra para substituir" : "Cole a chave NVIDIA";
        document.getElementById("subNvidia").innerText = `${nvSelected.length} modelos selecionados`;
        renderCheckboxes("modelsNvidia", "nvidia", catalog.nvidia, nvSelected);

        // 2. OpenRouter
        const or = state.providers.openrouter || {};
        const swOr = document.getElementById("switchOpenRouter");
        const iOr = document.getElementById("inputOpenRouter");
        const orSelected = or.selectedModels || [];
        swOr.checked = Boolean(or.enabled && or.hasKey);
        iOr.placeholder = or.hasKey ? "Chave salva; cole outra para substituir" : "Cole a chave OpenRouter";
        document.getElementById("subOpenRouter").innerText = `${orSelected.length} modelos selecionados`;
        renderCheckboxes("modelsOpenRouter", "openrouter", catalog.openrouter, orSelected);

        // 3. Hermes
        const hm = state.providers.hermes || {};
        const swHm = document.getElementById("switchHermes");
        const hmSelected = hm.selectedModels || [];
        swHm.checked = Boolean(hm.enabled && hm.hasKey);
        
        const connectedBox = document.getElementById("hermesConnectedBox");
        const authBox = document.getElementById("hermesAuthBox");
        if (connectedBox && authBox && !currentNousDeviceCode) {
          if (hm.hasKey) {
            connectedBox.style.display = "block";
            authBox.style.display = "none";
          } else {
            connectedBox.style.display = "none";
            authBox.style.display = "flex";
          }
        }
        document.getElementById("subHermes").innerText = `${hmSelected.length} modelos selecionados`;
        renderCheckboxes("modelsHermes", "hermes", catalog.hermes, hmSelected);

        // 4. OpenCode Free (Zen) — desabilitado (OAuth indisponível)
        const oc = state.providers.opencode || {};
        const swOc = document.getElementById("switchOpenCode");
        const iOc = document.getElementById("inputOpenCode");
        const ocSelected = oc.selectedModels || [];
        if (swOc) {
          swOc.checked = false;
          swOc.disabled = true;
        }
        if (iOc) iOc.placeholder = "OAuth indisponível; cole um token manual se possuir";
        
        const ocConnBox = document.getElementById("opencodeConnectedBox");
        const ocAuthBox = document.getElementById("opencodeAuthBox");
        if (ocConnBox && ocAuthBox) {
          ocConnBox.style.display = "none";
          ocAuthBox.style.display = "flex";
        }
        const subOc = document.getElementById("subOpenCode");
        if (subOc) subOc.innerText = "OAuth indisponível no momento";
        renderCheckboxes("modelsOpenCode", "opencode", catalog.opencode, ocSelected);

        // 4b. DeepAI Code Free
        const da = state.providers.deepai || {};
        const swDa = document.getElementById("switchDeepAI");
        const iDa = document.getElementById("inputDeepAI");
        const daSelected = da.selectedModels || [];
        if (swDa) swDa.checked = Boolean(da.enabled && da.hasKey);
        if (iDa) iDa.placeholder = da.hasToken ? "Token dc_ ativo; cole outro para substituir" : "Cole o token dc_...";

        const daConnBox = document.getElementById("deepaiConnectedBox");
        const daAuthBox = document.getElementById("deepaiAuthBox");
        const daConnLabel = document.getElementById("deepaiConnectedLabel");
        const daConnSub = document.getElementById("deepaiConnectedSub");
        if (daConnBox && daAuthBox && !currentDeepAIEnrollmentId) {
          if (da.hasKey) {
            daConnBox.style.display = "block";
            daAuthBox.style.display = "none";
            if (daConnLabel) {
              daConnLabel.innerText = da.username ? `Conectado: ${da.username}` : "DeepAI Code conectado";
            }
            if (daConnSub) {
              daConnSub.innerText = da.hasToken
                ? "Autenticado via OAuth PKCE."
                : "Dispositivo registrado.";
            }
          } else {
            daConnBox.style.display = "none";
            daAuthBox.style.display = "flex";
          }
        }
        const subDa = document.getElementById("subDeepAI");
        if (subDa) subDa.innerText = `${daSelected.length} modelos selecionados`;
        renderCheckboxes("modelsDeepAI", "deepai", catalog.deepai, daSelected);

        // 5. Super Fallback
        const swSuper = document.getElementById("switchSuper");
        swSuper.checked = Boolean(state.superFallbackEnabled);
        const topModelName = (state.superChain && state.superChain.length > 0) ? state.superChain[0].name.split(' ')[0] : null;
        document.getElementById("subSuperCount").innerText = topModelName 
          ? `${state.activeTargetsCount} modelos, primeiro: ${topModelName}` 
          : `${state.activeTargetsCount} modelos combinados`;
        renderChainStrip(state.superChain || []);
        renderSuperOrderList(state.superChain);

        // 6. Multi-Agents Engine (MCP)
        const isMulti = Boolean(state.multiAgentsEnabled !== false);
        const swMulti = document.getElementById("switchMultiAgents");
        const swMultiModal = document.getElementById("switchMultiAgentsModal");
        if (swMulti) swMulti.checked = isMulti;
        if (swMultiModal) swMultiModal.checked = isMulti;
        const subMulti = document.getElementById("subMultiAgents");
        if (subMulti) {
          subMulti.innerText = isMulti ? "Subagentes ativos" : "Subagentes desligados";
          subMulti.classList.toggle("is-on", isMulti);
        }

        // 7. PC Control (MCP)
        const isPc = Boolean(state.pcControlEnabled);
        const swPc = document.getElementById("switchPcControl");
        if (swPc) swPc.checked = isPc;
        const subPc = document.getElementById("subPcControl");
        if (subPc) {
          subPc.innerText = isPc ? "Ativo no Harness e Codex" : "Desligado (perigoso)";
          subPc.classList.toggle("is-on", isPc);
        }

        // Render Data Visualizations in the right pane
        renderDataVisualizations(state);

      } catch (err) {
        console.error("Erro no refreshState:", err);
      } finally {
        isRefreshing = false;
      }
    }

    async function saveProvider(prov) {
      setConsole("Salvando credencial...", "normal");
      let key = "";
      if (prov === "nvidia") key = document.getElementById("inputNvidia").value.trim();
      if (prov === "openrouter") key = document.getElementById("inputOpenRouter").value.trim();
      if (prov === "opencode") key = document.getElementById("inputOpenCode").value.trim();
      if (prov === "deepai") key = document.getElementById("inputDeepAI").value.trim();
      if (!key) { setConsole("Cole uma chave para salvar. Use o switch para desativar.", "err"); return; }

      const res = await window.pywebview.api.save_key(prov, key);
      if (res.success) {
        setConsole("Provedor " + prov + " salvo e sincronizado.", "ok");
        refreshState();
        const modalToClose = prov === 'nvidia' ? 'modalNvidia' : (prov === 'openrouter' ? 'modalOpenRouter' : (prov === 'deepai' ? 'modalDeepAI' : 'modalOpenCode'));
        closeModal(modalToClose);
      } else {
        setConsole("Erro: " + res.message, "err");
      }
    }

    let currentNousDeviceCode = null;
    let nousPollTimer = null;
    let currentNousVerifyUrl = null;

    async function startNousDeviceFlow() {
      const btn = document.getElementById("btnStartNousFlow");
      if (btn) {
        btn.disabled = true;
        btn.innerText = "Conectando ao portal da Nous...";
      }
      setConsole("Iniciando login no portal da Nous Research...", "normal");

      try {
        const res = await window.pywebview.api.start_hermes_device_login();
        if (btn) {
          btn.disabled = false;
          btn.innerText = "Conectar com Nous Portal (navegador)";
        }
        if (!res.success) {
          setConsole("Erro ao iniciar login Nous: " + (res.message || res.error), "err");
          return;
        }

        currentNousDeviceCode = res.device_code;
        currentNousVerifyUrl = res.verification_uri_complete;
        const hConn = document.getElementById("hermesConnectedBox");
        const hAuth = document.getElementById("hermesAuthBox");
        if (hConn) hConn.style.display = "none";
        if (hAuth) hAuth.style.display = "flex";
        document.getElementById("nousUserCode").innerText = res.user_code;
        document.getElementById("nousDeviceCard").style.display = "block";
        document.getElementById("nousPollStatus").innerText = "⏳ Aguardando aprovação no navegador...";
        document.getElementById("nousPollStatus").style.color = "var(--amber)";

        setConsole("Código gerado: " + res.user_code + ". Aprove no navegador.", "ok");

        if (nousPollTimer) clearInterval(nousPollTimer);
        nousPollTimer = setInterval(pollNousStatus, Math.max(2000, (res.interval || 3) * 1000));
      } catch (e) {
        if (btn) {
          btn.disabled = false;
          btn.innerText = "Conectar com Nous Portal (navegador)";
        }
        setConsole("Erro: " + e, "err");
      }
    }

    async function pollNousStatus() {
      if (!currentNousDeviceCode) return;
      try {
        const poll = await window.pywebview.api.poll_hermes_device_login(currentNousDeviceCode);
        if (poll.status === "completed") {
          clearInterval(nousPollTimer);
          nousPollTimer = null;
          currentNousDeviceCode = null;
          document.getElementById("nousDeviceCard").style.display = "none";
          setConsole("Autenticado com sucesso no portal da Nous!", "ok");
          refreshState();
        } else if (poll.status === "error") {
          clearInterval(nousPollTimer);
          nousPollTimer = null;
          currentNousDeviceCode = null;
          document.getElementById("nousPollStatus").innerText = (poll.message || "Falha na autenticação");
          document.getElementById("nousPollStatus").style.color = "var(--red)";
          setConsole("Erro de autenticação Nous: " + poll.message, "err");
        }
      } catch (e) {
        console.error("Erro no polling Nous:", e);
      }
    }

    function cancelNousLogin() {
      if (nousPollTimer) clearInterval(nousPollTimer);
      nousPollTimer = null;
      currentNousDeviceCode = null;
      document.getElementById("nousDeviceCard").style.display = "none";
      setConsole("Login cancelado.", "normal");
    }

    function openNousVerificationUrl() {
      if (currentNousVerifyUrl) {
        window.pywebview.api.open_browser_url(currentNousVerifyUrl);
      }
    }

    function copyNousCode() {
      const code = document.getElementById("nousUserCode").innerText;
      navigator.clipboard.writeText(code);
      setConsole("Código " + code + " copiado para a área de transferência!", "ok");
    }

    let currentOpenCodeDeviceCode = null;
    let openCodePollTimer = null;
    let currentOpenCodeVerifyUrl = null;

    async function startOpenCodeDeviceFlow() {
      setConsole("OAuth do OpenCode está indisponível no momento.", "err");
      return;
    }

    async function pollOpenCodeStatus() {
      if (!currentOpenCodeDeviceCode) return;
      try {
        const poll = await window.pywebview.api.poll_opencode_device_login(currentOpenCodeDeviceCode);
        if (poll.status === "completed") {
          clearInterval(openCodePollTimer);
          openCodePollTimer = null;
          currentOpenCodeDeviceCode = null;
          document.getElementById("opencodeDeviceCard").style.display = "none";
          setConsole(poll.message || "Autenticado com sucesso no console OpenCode!", "ok");
          refreshState();
        } else if (poll.status === "error") {
          clearInterval(openCodePollTimer);
          openCodePollTimer = null;
          currentOpenCodeDeviceCode = null;
          document.getElementById("opencodePollStatus").innerText = (poll.message || "Falha na autenticação");
          document.getElementById("opencodePollStatus").style.color = "var(--red)";
          setConsole("Erro de autenticação OpenCode: " + poll.message, "err");
        }
      } catch (e) {
        console.error("Erro no polling OpenCode:", e);
      }
    }

    function cancelOpenCodeLogin() {
      if (openCodePollTimer) clearInterval(openCodePollTimer);
      openCodePollTimer = null;
      currentOpenCodeDeviceCode = null;
      document.getElementById("opencodeDeviceCard").style.display = "none";
      setConsole("Login OpenCode cancelado.", "normal");
      refreshState();
    }

    function openOpenCodeVerificationUrl() {
      if (currentOpenCodeVerifyUrl) {
        window.pywebview.api.open_browser_url(currentOpenCodeVerifyUrl);
      }
    }

    function copyOpenCodeCode() {
      const code = document.getElementById("opencodeUserCode").innerText;
      navigator.clipboard.writeText(code);
      setConsole("Código " + code + " copiado para a área de transferência!", "ok");
    }

    let currentDeepAIEnrollmentId = null;
    let deepaiPollTimer = null;
    let currentDeepAIVerifyUrl = null;

    async function syncDeepAILiveModels() {
      setConsole("Consultando API do DeepAI Code para atualizar catálogo...", "normal");
      const res = await window.pywebview.api.refresh_deepai_models();
      if (res.success) {
        setConsole(`DeepAI Code sincronizado: ${res.count} modelos encontrados!`, "ok");
        refreshState();
      } else {
        setConsole("Erro ao sincronizar DeepAI: " + res.message, "err");
      }
    }

    async function detectDeepAICredentials() {
      setConsole("Detectando instalação local do DeepAI Code...", "normal");
      const res = await window.pywebview.api.detect_deepai();
      if (res.success) {
        setConsole(res.message, "ok");
        refreshState();
      } else {
        setConsole(res.message || "Nenhuma credencial local do DeepAI Code encontrada.", "err");
      }
    }

    async function startDeepAIDeviceFlow() {
      const btn = document.getElementById("btnStartDeepAIFlow");
      if (btn) {
        btn.disabled = true;
        btn.innerText = "Abrindo login DeepAI...";
      }
      setConsole("Iniciando login OAuth PKCE no DeepAI Code...", "normal");

      try {
        const res = await window.pywebview.api.start_deepai_device_login();
        if (btn) {
          btn.disabled = false;
          btn.innerText = "Conectar com DeepAI Code";
        }
        if (!res.success) {
          setConsole("Erro ao iniciar login DeepAI: " + (res.message || res.error), "err");
          return;
        }

        currentDeepAIEnrollmentId = res.enrollment_id;
        currentDeepAIVerifyUrl = res.verification_uri_complete || res.verification_uri;
        const daConn = document.getElementById("deepaiConnectedBox");
        const daAuth = document.getElementById("deepaiAuthBox");
        if (daConn) daConn.style.display = "none";
        if (daAuth) daAuth.style.display = "flex";
        document.getElementById("deepaiDeviceCard").style.display = "block";
        document.getElementById("deepaiPollStatus").innerText = "⏳ Aguardando login no navegador...";
        document.getElementById("deepaiPollStatus").style.color = "var(--deepai-cyan)";

        setConsole("Conclua o login DeepAI no navegador.", "ok");

        if (deepaiPollTimer) clearInterval(deepaiPollTimer);
        deepaiPollTimer = setInterval(pollDeepAIStatus, 1500);
      } catch (e) {
        if (btn) {
          btn.disabled = false;
          btn.innerText = "Conectar com DeepAI Code";
        }
        setConsole("Erro: " + e, "err");
      }
    }

    async function pollDeepAIStatus() {
      if (!currentDeepAIEnrollmentId) return;
      try {
        const poll = await window.pywebview.api.poll_deepai_device_login(currentDeepAIEnrollmentId);
        if (poll.status === "completed") {
          clearInterval(deepaiPollTimer);
          deepaiPollTimer = null;
          currentDeepAIEnrollmentId = null;
          document.getElementById("deepaiDeviceCard").style.display = "none";
          setConsole(poll.message || "Dispositivo aprovado no DeepAI Code!", "ok");
          refreshState();
        } else if (poll.status === "error") {
          clearInterval(deepaiPollTimer);
          deepaiPollTimer = null;
          currentDeepAIEnrollmentId = null;
          document.getElementById("deepaiPollStatus").innerText = (poll.message || "Falha na autenticação");
          document.getElementById("deepaiPollStatus").style.color = "var(--red)";
          setConsole("Erro de autenticação DeepAI: " + poll.message, "err");
        }
      } catch (e) {
        console.error("Erro no polling DeepAI:", e);
      }
    }

    function cancelDeepAILogin() {
      if (deepaiPollTimer) clearInterval(deepaiPollTimer);
      deepaiPollTimer = null;
      const eid = currentDeepAIEnrollmentId || "";
      currentDeepAIEnrollmentId = null;
      if (window.pywebview && window.pywebview.api && window.pywebview.api.cancel_deepai_device_login) {
        window.pywebview.api.cancel_deepai_device_login(eid);
      }
      document.getElementById("deepaiDeviceCard").style.display = "none";
      setConsole("Login DeepAI cancelado.", "normal");
      refreshState();
    }

    function openDeepAIVerificationUrl() {
      if (currentDeepAIVerifyUrl) {
        window.pywebview.api.open_browser_url(currentDeepAIVerifyUrl);
      }
    }

    function copyDeepAICode() {
      const code = document.getElementById("deepaiUserCode").innerText;
      navigator.clipboard.writeText(code);
      setConsole("Código " + code + " copiado para a área de transferência!", "ok");
    }

    function toggleManualToken() {
      const box = document.getElementById("manualTokenBox");
      const wasHidden = box.hidden || box.style.display === "none";
      box.hidden = false;
      box.style.display = wasHidden ? "block" : "none";
    }

    async function saveManualHermesToken() {
      const val = document.getElementById("inputHermesManual").value.trim();
      if (!val) return;
      setConsole("Salvando token manual...", "normal");
      const res = await window.pywebview.api.save_key("hermes", val);
      if (res.success) {
        setConsole("Token Hermes salvo com sucesso!", "ok");
        document.getElementById("inputHermesManual").value = "";
        document.getElementById("manualTokenBox").style.display = "none";
        refreshState();
      } else {
        setConsole("Erro: " + res.message, "err");
      }
    }

    async function applyAll() {
      const btn = document.getElementById("btnApplyAll");
      btn.disabled = true;
      setConsole("Injetando e padronizando no Codex...", "normal");
      const res = await window.pywebview.api.apply_all();
      btn.disabled = false;
      if (res.success) {
        setConsole("Super Fallback ativado no Codex.", "ok");
        refreshState();
        closeModal('modalSuper');
      } else {
        setConsole("Erro: " + res.message, "err");
      }
    }

    async function testChain(alias) {
      setConsole("Testando rota [" + alias + "]...", "normal");
      const res = await window.pywebview.api.test_alias(alias);
      if (res.success) {
        setConsole("[" + alias + "]: " + res.reply.slice(0, 50), "ok");
      } else {
        setConsole("Falha [" + alias + "]: " + res.reply, "err");
      }
    }

    async function restartProxy() {
      setConsole("Reiniciando proxy...", "normal");
      const res = await window.pywebview.api.restart_proxy();
      if (res.success) {
        setConsole("Proxy reiniciado.", "ok");
      } else {
        setConsole("Erro: " + res.message, "err");
      }
    }

    function renderSmartAnalyzeProgress(st) {
      const box = document.getElementById("smartAnalyzeProgressBox");
      const stepEl = document.getElementById("smartAnalyzeStepText");
      const pctEl = document.getElementById("smartAnalyzePctText");
      const fillEl = document.getElementById("smartAnalyzeBarFill");
      const logsEl = document.getElementById("smartAnalyzeLogs");
      if (!box || !st) return;
      box.hidden = false;
      const pct = Math.max(0, Math.min(100, Number(st.percent || 0)));
      if (stepEl) stepEl.innerText = st.message || "Analisando...";
      if (pctEl) pctEl.innerText = `${pct}%`;
      if (fillEl) fillEl.style.width = `${pct}%`;
      if (logsEl && Array.isArray(st.logs)) {
        logsEl.innerText = st.logs.join("\n");
        logsEl.scrollTop = logsEl.scrollHeight;
      }
      if (st.message) {
        const prefix = st.step ? `[${st.step} ${pct}%] ` : "";
        setConsole(`${prefix}${st.message}`, st.step === "erro" ? "err" : "normal");
      }
    }

    async function smartAnalyzeModels() {
      const btns = [document.getElementById("btnSmartAnalyzeRow"), document.getElementById("btnSmartAnalyzeModal")].filter(Boolean);
      btns.forEach(b => { b.disabled = true; });
      const rowBtn = document.getElementById("btnSmartAnalyzeRow");
      const oldRowText = rowBtn ? rowBtn.innerText : "Analisar IA";
      if (rowBtn) rowBtn.innerText = "Analisando...";
      renderSmartAnalyzeProgress({ percent: 5, step: "0/4", message: "Iniciando análise com juízes disponíveis...", logs: ["[0/4] Iniciando..."] });

      const pollTimer = setInterval(async () => {
        try {
          const st = await window.pywebview.api.get_smart_analyze_status();
          if (st) renderSmartAnalyzeProgress(st);
        } catch (_) {}
      }, 450);

      try {
        const res = await window.pywebview.api.smart_analyze_models();
        const st = await window.pywebview.api.get_smart_analyze_status();
        if (st) renderSmartAnalyzeProgress(st);
        if (res && res.success) {
          setConsole(`IA (${res.judge}) manteve ${res.keptCount} modelos e removeu ${res.droppedCount} fracos.`, "ok");
          refreshState();
        } else {
          setConsole("Falha na auto-análise: " + (res ? res.message : "desconhecido"), "err");
        }
      } catch (err) {
        setConsole("Erro na auto-análise: " + err, "err");
      } finally {
        clearInterval(pollTimer);
        if (rowBtn) rowBtn.innerText = oldRowText;
        btns.forEach(b => { b.disabled = false; });
      }
    }

    async function discoverModelsFor(provider = null, silent = false) {
      if (!window.pywebview || !window.pywebview.api) return;
      if (!silent) {
        setConsole(`Buscando novos modelos${provider ? ' em ' + provider : ''}...`, "normal");
      }
      try {
        const res = await window.pywebview.api.discover_models(provider);
        if (res && res.totalAdded > 0) {
          const summary = Object.entries(res.added || {})
            .map(([p, list]) => `${p}: ${list.length}`)
            .join(", ");
          setConsole(`Novos modelos detectados (${summary}).`, "ok");
          refreshState();
        } else if (!silent) {
          const errText = Object.entries((res && res.errors) || {})
            .map(([p, e]) => `${p}: ${e}`)
            .join("; ");
          setConsole(errText ? `Nenhum novo modelo (${errText}).` : "Nenhum novo modelo encontrado.", "normal");
        }
      } catch (err) {
        if (!silent) setConsole("Erro ao detectar modelos: " + err, "err");
      }
    }

    window.addEventListener('pywebviewready', () => {
      refreshState();
      discoverModelsFor(null, true);
      setInterval(() => {
        if (!document.hidden) refreshState();
      }, 6000);
    });
  
