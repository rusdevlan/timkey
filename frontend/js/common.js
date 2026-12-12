import {api} from "./api.js";
export const $ = id => document.getElementById(id);
export const keyLabels = {
    in_zone:"Обнаружен в зоне", low_confidence:"Переход / низкая уверенность",
    temporarily_lost:"Временно не обнаруживается", unconfirmed:"Местоположение не подтверждено",
    no_data:"Нет данных", inactive:"Выключен"
};
export const labels = {...keyLabels, online:"В сети", offline:"Не в сети", unknown:"Неизвестно"};
export function el(tag, value, cls) {
    const node = document.createElement(tag);
    if (value != null) node.textContent = value;
    if (cls) node.className = cls;
    return node;
}
export function badge(code) { return el("span", labels[code] ?? code, "badge " + code); }
export function seen(value) {
    if (!value) return "—";
    const date = new Date(value), mins = Math.max(0, Math.floor((Date.now() - date) / 60000));
    const time = el("time", date.toLocaleString("ru-RU"));
    time.dateTime = value;
    time.append(el("small", mins ? mins + " мин назад" : "только что"));
    return time;
}
export function confidence(value) {
    if (value == null) return "—";
    const box = el("span"), meter = el("meter");
    meter.min = 0; meter.max = 1; meter.value = value;
    meter.setAttribute("aria-label", "Уверенность");
    box.append(meter, Math.round(100 * value) + "%");
    return box;
}
export function link(key) {
    const a = el("a", key.title);
    a.href = "key.html?id=" + encodeURIComponent(key.key_id);
    return a;
}
export function table(target, heads, rows, empty) {
    if (!rows.length) { $(target).replaceChildren(el("p", empty, "empty")); return; }
    const grid = el("table"), header = grid.createTHead().insertRow(), body = grid.createTBody();
    for (const name of heads) header.append(el("th", name));
    for (const row of rows) {
        const tr = body.insertRow();
        for (const value of row) tr.insertCell().append(value ?? "—");
    }
    const wrap = el("div", null, "table-wrap");
    wrap.append(grid); $(target).replaceChildren(wrap);
}
export function choices(select, items, placeholder) {
    const prev = select.value;
    const options = items.map(([id,text]) => new Option(text,String(id)));
    if (placeholder !== undefined) options.unshift(new Option(placeholder,""));
    if (options.length === select.options.length && options.every((o,i) =>
        o.value === select.options[i].value && o.text === select.options[i].text)) return;
    select.replaceChildren(...options);
    if (options.some(o => o.value === prev)) select.value = prev;
}
// Только последний запрос может заменить данные после смены периода или фильтра.
export function monitor(load, render) {
    let generation = 0, pending = false;
    async function refresh() {
        const ticket = ++generation;
        pending = true;
        try {
            const data = await load();
            if (ticket !== generation) return;
            await render(data);
            if (ticket !== generation) return;
            $("notice").textContent = "";
            $("updated").textContent = "Обновлено в " + new Date().toLocaleTimeString("ru-RU");
        } catch (e) {
            if (ticket === generation) $("notice").textContent = e.status && e.status < 500 ?
                e.message : "Нет связи с сервером. Повтор через 10 секунд.";
        } finally { if (ticket === generation) pending = false; }
    }
    refresh();
    setInterval(() => { if (!pending) refresh(); },10000);
    return refresh;
}
async function health() {
    try {
        const h = await api("health");
        $("health").textContent = h.db !== "ok" ? "Ошибка базы" : h.mqtt_connected ? "Сервер в сети" : "Сервер в сети · MQTT отключён";
        $("health").className = h.db !== "ok" ? "bad" : h.mqtt_connected ? "good" : "low_confidence";
    } catch { $("health").textContent = "Нет связи с сервером"; $("health").className = "bad"; }
}
health(); setInterval(health,10000);
