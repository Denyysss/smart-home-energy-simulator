/**
 * js/share.js — Генерація справжнього офлайн QR-коду (ISO/IEC 18004), обмін розрахунками за кодом ED-XXXX та режим проєктора.
 */

import { $, activeHouse, addEvent, apiFetch, ctx, esc, fmt, limitOf, lucideTag, toast } from "./api.js";

// Чистий офлайн-генератор QR-коду (Version 4-L, 33x33, до 78 байт UTF-8) з білою рамкою 4 модулі
export function makeQrSvg(text) {
    const rawBytes = Array.from(new TextEncoder().encode(text)).slice(0, 78);
    const N = 33, DATA_CW = 80, EC_CW = 20;
    const bits = [];
    const pushBits = (val, len) => {
        for (let i = len - 1; i >= 0; i--) bits.push((val >> i) & 1);
    };

    pushBits(0b0100, 4);
    pushBits(rawBytes.length, 8);
    rawBytes.forEach(b => pushBits(b, 8));
    for (let i = 0; i < 4 && bits.length < DATA_CW * 8; i++) bits.push(0);
    while (bits.length % 8 !== 0) bits.push(0);

    const data = [];
    for (let i = 0; i < bits.length; i += 8) {
        let b = 0;
        for (let j = 0; j < 8; j++) b = (b << 1) | bits[i + j];
        data.push(b);
    }
    const pads = [0xec, 0x11];
    let pi = 0;
    while (data.length < DATA_CW) data.push(pads[pi++ % 2]);

    const exp = new Uint8Array(512), log = new Uint8Array(256);
    let x = 1;
    for (let i = 0; i < 255; i++) {
        exp[i] = x;
        log[x] = i;
        x <<= 1;
        if (x & 0x100) x ^= 0x11d;
    }
    for (let i = 255; i < 512; i++) exp[i] = exp[i - 255];
    const mul = (a, b) => (a === 0 || b === 0 ? 0 : exp[log[a] + log[b]]);

    let gen = [1];
    for (let i = 0; i < EC_CW; i++) {
        const next = new Array(gen.length + 1).fill(0);
        for (let j = 0; j < gen.length; j++) {
            next[j] ^= gen[j];
            next[j + 1] ^= mul(gen[j], exp[i]);
        }
        gen = next;
    }

    const ec = new Uint8Array(EC_CW);
    for (const d of data) {
        const factor = d ^ ec[0];
        for (let i = 0; i < EC_CW - 1; i++) ec[i] = ec[i + 1] ^ mul(gen[i + 1], factor);
        ec[EC_CW - 1] = mul(gen[EC_CW], factor);
    }

    const msgBits = [];
    for (const cw of [...data, ...ec]) {
        for (let i = 7; i >= 0; i--) msgBits.push((cw >> i) & 1);
    }

    const mat = Array.from({ length: N }, () => new Array(N).fill(0));
    const used = Array.from({ length: N }, () => new Array(N).fill(false));
    const setMod = (r, c, v) => {
        mat[r][c] = v ? 1 : 0;
        used[r][c] = true;
    };

    const placeFinder = (r0, c0) => {
        for (let r = -1; r <= 7; r++) {
            for (let c = -1; c <= 7; c++) {
                const rr = r0 + r, cc = c0 + c;
                if (rr < 0 || rr >= N || cc < 0 || cc >= N) continue;
                const on =
                    (r >= 0 && r <= 6 && (c === 0 || c === 6)) ||
                    (c >= 0 && c <= 6 && (r === 0 || r === 6)) ||
                    (r >= 2 && r <= 4 && c >= 2 && c <= 4);
                setMod(rr, cc, on);
            }
        }
    };
    placeFinder(0, 0);
    placeFinder(0, N - 7);
    placeFinder(N - 7, 0);

    for (let r = -2; r <= 2; r++) {
        for (let c = -2; c <= 2; c++) {
            setMod(24 + r, 24 + c, Math.max(Math.abs(r), Math.abs(c)) !== 1);
        }
    }

    for (let i = 8; i < N - 8; i++) {
        if (!used[6][i]) setMod(6, i, i % 2 === 0);
        if (!used[i][6]) setMod(i, 6, i % 2 === 0);
    }
    setMod(N - 8, 8, 1);

    for (let i = 0; i < 9; i++) {
        if (!used[8][i]) used[8][i] = true;
        if (!used[i][8]) used[i][8] = true;
    }
    for (let i = 0; i < 8; i++) {
        used[8][N - 1 - i] = true;
        if (i < 7) used[N - 1 - i][8] = true;
    }

    let bi = 0, up = true;
    for (let col = N - 1; col > 0; col -= 2) {
        if (col === 6) col--;
        for (let step = 0; step < N; step++) {
            const r = up ? N - 1 - step : step;
            for (let dc = 0; dc < 2; dc++) {
                const c = col - dc;
                if (!used[r][c]) {
                    const bit = bi < msgBits.length ? msgBits[bi++] : 0;
                    mat[r][c] = bit ^ ((r + c) % 2 === 0 ? 1 : 0);
                }
            }
        }
        up = !up;
    }

    const fmtBits = 0x77c4;
    const fBit = idx => (fmtBits >> idx) & 1;
    const tlCols = [0, 1, 2, 3, 4, 5, 7, 8];
    for (let i = 0; i < 8; i++) mat[8][tlCols[i]] = fBit(14 - i);
    const tlRows = [7, 5, 4, 3, 2, 1, 0];
    for (let i = 0; i < 7; i++) mat[tlRows[i]][8] = fBit(6 - i);
    for (let i = 0; i < 7; i++) mat[N - 1 - i][8] = fBit(14 - i);
    for (let i = 0; i < 8; i++) mat[8][N - 8 + i] = fBit(7 - i);

    let path = "";
    for (let r = 0; r < N; r++) {
        for (let c = 0; c < N; c++) {
            if (mat[r][c]) path += `M${c + 4},${r + 4}h1v1h-1z`;
        }
    }
    return `<svg viewBox="0 0 ${N + 8} ${N + 8}" style="width:100%;height:100%;display:block" shape-rendering="crispEdges"><rect width="${N + 8}" height="${N + 8}" fill="#ffffff"/><path d="${path}" fill="#0B1120"/></svg>`;
}

let _lastShareData = null;

function publicBaseUrl() {
    if (location.protocol.startsWith("http") && location.hostname !== "localhost" && location.hostname !== "127.0.0.1") {
        return location.origin;
    }
    if (location.protocol.startsWith("http") && location.port === "8000") {
        return location.origin;
    }
    return "https://smart-home-energy-simulator.onrender.com";
}

export async function openShareModal(initialTab = "calc", prefillCode = "") {
    const h = activeHouse();
    const sim = ctx.sim;

    ctx.openForm({
        title: "Поділитися розрахунком / QR-код",
        hideSave: true,
        fields: [{
            type: "html",
            key: "sh",
            html: `
                <div class="auth-tabs" style="grid-template-columns:1fr 1fr 1fr;margin-top:8px">
                    <button type="button" id="shTabCalc" class="active" onclick="switchShareTab('calc')">Мій розрахунок</button>
                    <button type="button" id="shTabProj" onclick="switchShareTab('proj')">Проєктор (зал)</button>
                    <button type="button" id="shTabImp" onclick="switchShareTab('imp')">Ввести код</button>
                </div>

                <div id="shPaneCalc" style="margin-top:12px">
                    <div class="muted" style="margin:0 0 10px">Генеруємо короткий код конфігурації «${esc(h.name)}»...</div>
                </div>

                <div id="shPaneProj" style="display:none;margin-top:12px;text-align:center">
                    <div class="qr-frame lg" id="shQrProj"></div>
                    <div style="font-size:1rem;font-weight:800;margin-top:10px">Скануйте зі смартфона</div>
                    <small class="muted" style="margin:4px 0 8px">50+ одночасних гостьових сесій • Код прикладу: <b id="shProjCode" style="color:var(--y);font-family:var(--font-mono)">—</b></small>
                </div>

                <div id="shPaneImp" style="display:none;margin-top:12px">
                    <small class="muted" style="margin:0 0 8px">Введіть короткий код одногрупника або викладача (формат <code>ED-XXXX</code>), щоб завантажити набір приладів, тарифи та графік у поточний будинок:</small>
                    <div style="display:flex;gap:8px;margin-top:8px">
                        <input class="f-i" id="shImpInput" placeholder="Напр. ED-7K4M" value="${esc(prefillCode)}" style="text-transform:uppercase;font-family:var(--font-mono);font-weight:700">
                        <button type="button" class="btn-y" onclick="importHouseByShareCode()">Завантажити</button>
                    </div>
                </div>
            `,
        }],
    });

    switchShareTab(initialTab);

    try {
        const res = await apiFetch(`/api/houses/${h.id}/share`, { method: "POST" });
        _lastShareData = res;
        const base = publicBaseUrl();
        const shareUrl = `${base}/?share=${res.code}`;
        const kwhTxt = sim ? `${fmt(sim.total_kwh)} кВт·год/доба` : `${h.appliances.length} приладів`;
        const costTxt = sim ? `${fmt(sim.total_cost)} грн/доба` : `ліміт ${limitOf(h)} Вт`;

        const calcEl = $("shPaneCalc");
        if (calcEl) {
            calcEl.innerHTML = `
                <div class="gpv-preview-box" style="margin-top:0;display:flex;justify-content:space-between;align-items:center;gap:10px">
                    <div>
                        <div style="font-weight:700;font-size:.9rem">${esc(h.name)}</div>
                        <div class="muted" style="margin:2px 0 0">${kwhTxt} • ${costTxt}</div>
                    </div>
                    <div style="text-align:right">
                        <small class="muted" style="margin:0">Код імпорту</small>
                        <div style="font-family:var(--font-mono);font-weight:800;font-size:1.05rem;color:var(--y)">${esc(res.code)}</div>
                    </div>
                </div>
                <div style="display:flex;align-items:center;gap:14px;margin-top:12px;flex-wrap:wrap;justify-content:center">
                    <div class="qr-frame" id="shQrCalc">${makeQrSvg(shareUrl)}</div>
                    <div style="flex:1;min-width:190px;display:flex;flex-direction:column;gap:8px">
                        <button type="button" class="btn-y btn-ic" style="justify-content:center" onclick="copyShareValue('url')">
                            ${lucideTag("link")}<span>Скопіювати посилання</span>
                        </button>
                        <button type="button" class="btn-g btn-ic" style="justify-content:center" onclick="copyShareValue('code')">
                            ${lucideTag("copy")}<span>Скопіювати код ${esc(res.code)}</span>
                        </button>
                    </div>
                </div>`;
            if (window.lucide) window.lucide.createIcons({ root: calcEl });
        }
        if ($("shQrProj")) $("shQrProj").innerHTML = makeQrSvg(base);
        if ($("shProjCode")) $("shProjCode").textContent = res.code;
    } catch (e) {
        if ($("shPaneCalc")) $("shPaneCalc").innerHTML = `<div class="auth-err">${esc(e.message)}</div>`;
    }
}

export function switchShareTab(tab) {
    $("shTabCalc")?.classList.toggle("active", tab === "calc");
    $("shTabProj")?.classList.toggle("active", tab === "proj");
    $("shTabImp")?.classList.toggle("active", tab === "imp");
    if ($("shPaneCalc")) $("shPaneCalc").style.display = tab === "calc" ? "block" : "none";
    if ($("shPaneProj")) $("shPaneProj").style.display = tab === "proj" ? "block" : "none";
    if ($("shPaneImp")) $("shPaneImp").style.display = tab === "imp" ? "block" : "none";
}

export function copyShareValue(kind) {
    if (!_lastShareData) return;
    const val = kind === "code" ? _lastShareData.code : `${publicBaseUrl()}/?share=${_lastShareData.code}`;
    if (navigator.clipboard) navigator.clipboard.writeText(val).catch(() => {});
    toast(kind === "code" ? `Код ${_lastShareData.code} скопійовано!` : "Посилання скопійовано!");
}

export async function importHouseByShareCode() {
    const raw = ($("shImpInput")?.value || "").trim().toUpperCase();
    if (!raw) {
        toast("Введіть код формату ED-XXXX");
        return;
    }
    const h = activeHouse();
    try {
        const updated = await apiFetch(`/api/houses/${h.id}/import-share/${encodeURIComponent(raw)}`, {
            method: "POST",
        });
        Object.assign(h, updated);
        addEvent("ok", "Імпортовано конфігурацію", `За кодом ${raw} (${h.appliances.length} приладів)`);
        if (ctx.closeModal) ctx.closeModal();
        if (ctx.onRefresh) await ctx.onRefresh();
        toast(`Конфігурацію ${raw} завантажено у будинок!`);
    } catch (e) {
        toast(e.message);
    }
}

export function checkPendingShareUrlParam() {
    const params = new URLSearchParams(location.search);
    const shareCode = params.get("share") || params.get("s");
    if (!shareCode) return;
    // Прибираємо параметр із URL, щоб не відкривалось повторно при оновленні
    const cleanUrl = location.pathname + location.hash;
    history.replaceState(null, "", cleanUrl);
    setTimeout(() => {
        if (ctx.state.auth?.token) {
            openShareModal("imp", shareCode.toUpperCase());
        } else {
            sessionStorage.setItem("energydim_pending_share", shareCode.toUpperCase());
        }
    }, 350);
}

export function consumePendingShareAfterLogin() {
    const code = sessionStorage.getItem("energydim_pending_share");
    if (!code) return;
    sessionStorage.removeItem("energydim_pending_share");
    setTimeout(() => openShareModal("imp", code), 250);
}
