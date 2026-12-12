import {api} from "./api.js";
import {$,el,table,link,seen,badge,labels,keyLabels,choices,monitor,confidence} from "./common.js";
import {overview,matchesStatus} from "./floor-plan.js";
import {createFloor} from "./floor-view.js";
import {problems,warningText} from "./equipment.js";

let keys = [];
const floor = createFloor(zoneId => {
    $("zone").value = zoneId;
    filter();
});

function filter() {
    const q = $("query").value.trim().toLowerCase();
    const rows = keys.filter(k => (!q || [k.title,k.beacon_id].some(s => s.toLowerCase().includes(q))) &&
        floor.matches(k) &&
        (!$("zone").value || $("zone").value === k.zone?.zone_id) &&
        matchesStatus(k,$("status").value));
    const number = floor.selectedRoom();
    $("found").textContent = (number ? "Помещение "+number+" · " : "")+"Показано "+rows.length+" из "+keys.length;
    table("keys",["Ключ","Комната","Статус","Обнаружен","Уверенность","Заряд"],rows.map(k =>
        [link(k),k.zone?.title,badge(k.status),seen(k.last_seen_at),confidence(k.confidence),
         k.battery_percent == null ? "—" : k.battery_percent + "%"]),keys.length ? "По вашему запросу ключей нет" : "Ключи не зарегистрированы");
}

function showOverview(boards) {
    const stats = overview(keys,boards);
    for (const id of ["total","inZone","low","lost","noData"]) $(id).textContent = stats[id];
    $("total").parentElement.title = "Активных: "+stats.active+" · Выключенных: "+(stats.total-stats.active);
    $("disabled-count").textContent = stats.total > stats.active ? "Выкл. "+(stats.total-stats.active) : "";
    $("online").textContent = stats.online+" / "+stats.boards;
    $("lost").parentElement.classList.toggle("alert",stats.lost > 0);
    const affected = boards.filter(b => problems(b).length);
    $("online").parentElement.classList.toggle("alert",affected.length > 0);
    const issues = [
        ...affected.map(b => {
            const a = el("a",b.title);
            a.href = "scanners.html";
            const state = b.status === "online" ? el("span",warningText(b),"badge temporarily_lost") : badge(b.status);
            return [a,state,b.zone.title];
        }),
        ...keys.filter(k => k.active && k.status !== "in_zone")
            .map(k => [link(k),badge(k.status),k.zone?.title])
    ];
    table("attention",["Объект","Состояние","Последняя зона"],issues,
        !boards.length ? "Платы не зарегистрированы" : !stats.active ? "Нет активных ключей" : "Все активные ключи в зоне, платы в сети");
}

function showEvents(events,boards,zones) {
    if (!events) {
        $("events").textContent = "Журнал временно недоступен";
        return;
    }
    const names = new Map(zones.map(z => [z.zone_id,z.title]));
    const zone = id => names.get(id) ?? id ?? "—";
    const types = {scanner_online:"Плата в сети",scanner_offline:"Плата отключена",
        unknown_beacon:"Неизвестный маячок",invalid_message:"Ошибка сообщения"};
    table("events",["Время","Объект","Событие"],events.map(e => {
        const key = keys.find(k => String(k.key_id) === e.object_id || k.beacon_id === e.object_id);
        const board = boards.find(b => b.scanner_id === e.object_id);
        const p = e.payload ?? {};
        let object = board?.title ?? e.object_id, description = types[e.event_type] ?? e.event_type;
        if (e.event_type === "zone_changed" || e.event_type === "status_changed") {
            object = key ? link(key) : e.object_id;
            if (e.event_type === "zone_changed") {
                description = zone(p.from ?? p.from_zone_id ?? p.old_zone_id)+" → "+zone(p.to ?? p.to_zone_id ?? p.new_zone_id);
            } else {
                const status = p.to ?? p.new_status ?? p.current ?? p.new_value;
                description = labels[status] ?? status ?? "Смена статуса";
            }
        }
        return [seen(e.created_at),object,description];
    }),"Событий пока нет");
}

function reset(status="") {
    $("query").value = $("zone").value = "";
    $("status").value = status;
    floor.showZone("");
    filter();
}
choices($("status"),[...Object.entries(keyLabels),["lost","Все потери сигнала"]],"Все статусы");
for (const id of ["query","status"]) $(id).addEventListener("input",filter);
$("zone").onchange = () => { floor.showZone($("zone").value); filter(); };
$("reset").onclick = () => reset();
for (const button of document.querySelectorAll("[data-status]")) {
    button.onclick = () => {
        reset(button.dataset.status);
        location.hash = "registry";
        $("registry").scrollIntoView();
    };
}
function highlightSection() {
    const registry = location.hash === "#registry";
    $(registry ? "overview-link" : "registry-link").removeAttribute("aria-current");
    $(registry ? "registry-link" : "overview-link").setAttribute("aria-current","page");
}
window.addEventListener("hashchange",highlightSection);
highlightSection();
monitor(() => Promise.all([api("keys"),api("zones"),api("scanners"),api("events?limit=6").catch(() => null)]),
([data,zones,boards,events]) => {
    keys = data;
    choices($("zone"),zones.map(z => [z.zone_id,z.title]),"Все комнаты");
    floor.update(zones,keys,boards);
    showOverview(boards);
    showEvents(events,boards,zones);
    filter();
});
