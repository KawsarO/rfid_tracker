// facility_map.js — Full-screen map. Zones, readers and gates come from /api/facility,
// tag positions from /locations (initial) and the /ws/live feed (updates).
const SVG_NS = "http://www.w3.org/2000/svg";
const WS_URL = (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws/live";

let facility = null;
const tags = {};          // epc -> latest location
let searchQuery = "";

const svg = document.getElementById("map");
const totalTagsEl = document.getElementById("totalTags");
const zoneListEl = document.getElementById("zoneList");
const searchInput = document.getElementById("searchInput");
const drawer = document.getElementById("historyDrawer");

const el = (tag, attrs = {}, text) => {
    const n = document.createElementNS(SVG_NS, tag);
    Object.entries(attrs).forEach(([k, v]) => n.setAttribute(k, v));
    if (text !== undefined) n.textContent = text;
    return n;
};
const signalColor = r => (r > -60 ? "#22c55e" : r >= -70 ? "#eab308" : "#ef4444");
const fmt = ts => (ts ? new Date(ts).toLocaleString() : "--");

function drawStatic() {
    const { width: W, height: H, background } = facility.map;
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.replaceChildren();
    if (background) {
        svg.append(el("image", { href: background, x: 0, y: 0, width: W, height: H, preserveAspectRatio: "none", opacity: 0.6 }));
    } else {
        const grid = el("g", { stroke: "#1e293b", "stroke-width": 1 });
        for (let x = 0; x <= W; x += 50) grid.append(el("line", { x1: x, y1: 0, x2: x, y2: H }));
        for (let y = 0; y <= H; y += 50) grid.append(el("line", { x1: 0, y1: y, x2: W, y2: y }));
        svg.append(grid);
    }
    for (const z of facility.zones) {
        const pts = z.polygon.map(p => p.join(",")).join(" ");
        const cx = z.polygon.reduce((s, p) => s + p[0], 0) / z.polygon.length;
        const cy = z.polygon.reduce((s, p) => s + p[1], 0) / z.polygon.length;
        svg.append(el("polygon", { points: pts, fill: z.color + "26", stroke: z.color, "stroke-width": 2 }));
        svg.append(el("text", { x: cx, y: cy, "text-anchor": "middle", fill: z.color, "font-size": 18, "font-weight": 700 }, z.name));
    }
    const readers = Object.fromEntries(facility.readers.map(r => [r.id, r]));
    for (const r of facility.readers) {
        svg.append(el("circle", { cx: r.x, cy: r.y, r: r.radius, fill: "none", stroke: "#64748b", "stroke-dasharray": "4 4" }));
        const box = el("rect", { x: r.x - 6, y: r.y - 6, width: 12, height: 12, fill: "#94a3b8" });
        box.append(el("title", {}, r.name));
        svg.append(box);
    }
    for (const g of facility.gates) {
        const r = readers[g.reader];
        if (!r) continue;
        svg.append(el("rect", { x: r.x - 34, y: r.y - 9, width: 68, height: 18, rx: 4, fill: "#0f172a", stroke: "#f59e0b" }));
        svg.append(el("text", { x: r.x, y: r.y + 4, "text-anchor": "middle", fill: "#f59e0b", "font-size": 11, "font-weight": 700 }, g.name));
    }
    svg.append(el("g", { id: "markers" }));
}

function render() {
    const layer = document.getElementById("markers");
    if (!layer) return;
    const q = searchQuery.toLowerCase();
    const visible = Object.values(tags).filter(t => !q || t.epc.toLowerCase().includes(q) || (t.asset_name || "").toLowerCase().includes(q));
    layer.replaceChildren();
    for (const t of visible) {
        const dot = el("circle", { cx: t.x, cy: t.y, r: 8, fill: signalColor(t.rssi_dbm), stroke: "#fff", "stroke-width": 1.5, style: "cursor:pointer" });
        dot.append(el("title", {}, `${t.asset_name || t.epc}\n${t.zone} · ${t.rssi_dbm} dBm`));
        dot.addEventListener("click", () => openDrawer(t));
        layer.append(dot);
    }
    totalTagsEl.textContent = visible.length;
    const counts = {};
    visible.forEach(t => (counts[t.zone] = (counts[t.zone] || 0) + 1));
    zoneListEl.replaceChildren(...facility.zones.map(z => {
        const li = document.createElement("li");
        const name = document.createElement("span");
        const count = document.createElement("strong");
        name.textContent = z.name;
        count.textContent = counts[z.name] || 0;
        count.style.color = z.color;
        li.append(name, count);
        return li;
    }));
}

async function openDrawer(t) {
    document.getElementById("drawerAssetName").textContent = t.asset_name || "Unregistered tag";
    document.getElementById("drawerEpc").textContent = t.epc;
    document.getElementById("drawerLocation").textContent = t.zone || "--";
    document.getElementById("drawerLastSeen").textContent = fmt(t.last_seen || t.timestamp);
    document.getElementById("drawerRssi").textContent = t.rssi_dbm != null ? `${t.rssi_dbm} dBm` : "--";
    document.getElementById("drawerReads").textContent = t.read_count ?? "--";
    const timeline = document.getElementById("historyTimeline");
    timeline.textContent = "Loading…";
    drawer.classList.add("open");
    try {
        const data = await (await fetch(`/assets/${encodeURIComponent(t.epc)}`)).json();
        timeline.replaceChildren(...(data.history || []).slice(0, 10).map(h => {
            const div = document.createElement("div");
            div.className = "timeline-item";
            for (const [cls, text] of [["tl-time", fmt(h.timestamp)], ["tl-zone", h.to_zone], ["tl-route", `from ${h.from_zone || "first seen"}`]]) {
                const d = document.createElement("div");
                d.className = cls;
                d.textContent = text;
                div.append(d);
            }
            return div;
        }));
        if (!timeline.children.length) timeline.textContent = "No movements recorded.";
    } catch {
        timeline.textContent = "Could not load history.";
    }
}

function connect() {
    const ws = new WebSocket(WS_URL);
    ws.onmessage = e => {
        const msg = JSON.parse(e.data);
        if (msg.type !== "tag_reads") return;
        msg.data.forEach(t => (tags[t.epc] = { ...tags[t.epc], ...t }));
        render();
    };
    ws.onclose = () => setTimeout(connect, 3000);
}

document.getElementById("closeDrawer").addEventListener("click", () => drawer.classList.remove("open"));
searchInput.addEventListener("input", e => { searchQuery = e.target.value; render(); });

(async () => {
    facility = await (await fetch("/api/facility")).json();
    document.title = `${facility.facility.name} — Facility Map`;
    drawStatic();
    (await (await fetch("/locations")).json()).forEach(t => (tags[t.epc] = t));
    render();
    connect();
})();
