import {api} from "./api.js";
import {$,el,table,link,seen,badge,labels,choices,monitor,confidence} from "./common.js";
let keys = [];
function filter() {
    const q = $("query").value.trim().toLowerCase();
    const rows = keys.filter(k => (!q || [k.title,k.beacon_id].some(s => s.toLowerCase().includes(q))) &&
        (!$("zone").value || $("zone").value === k.zone?.zone_id) &&
        (!$("status").value || $("status").value === k.status));
    table("keys",["Ключ","Комната","Статус","Обнаружен","Уверенность","Заряд"],rows.map(k =>
        [link(k),k.zone?.title,badge(k.status),seen(k.last_seen_at),confidence(k.confidence),
         k.battery_percent == null ? "—" : k.battery_percent + "%"]),keys.length ? "По вашему запросу ключей нет" : "Ключи не зарегистрированы");
}
choices($("status"),Object.entries(labels).slice(0,5),"Все статусы");
for (const id of ["query","zone","status"]) $(id).addEventListener("input",filter);
monitor(() => Promise.all([api("keys"),api("zones")]), ([data,zones]) => {
    keys = data;
    choices($("zone"),zones.map(z => [z.zone_id,z.title]),"Все комнаты");
    $("rooms").replaceChildren(...zones.map(z => {
        const room = el("button",z.title,"retro-btn");
        room.append(el("small","Плат: " + z.scanners_count + " · Ключей: " + z.keys_count));
        room.onclick = () => { $("zone").value = z.zone_id; filter(); $("zone").focus(); };
        return room;
    }));
    if (!zones.length) $("rooms").textContent = "Комнаты не зарегистрированы";
    filter();
});
