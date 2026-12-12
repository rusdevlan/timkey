import {api,observationsUrl} from "./api.js";
import {$,el,table,seen,badge,labels,monitor,confidence} from "./common.js";
import {keyStatistics,duration} from "./key-statistics.js";
const id = new URLSearchParams(location.search).get("id");
const range = $("range"), period = $("period");
let selected = {minutes:60};
period.onchange = () => {
    for (const field of [range.elements.from,range.elements.to]) {
        field.parentElement.hidden = period.value !== "custom";
        field.required = !field.parentElement.hidden;
        field.setCustomValidity("");
    }
};
range.oninput = () => range.elements.to.setCustomValidity("");
function interval() {
    const end = selected.to ?? Date.now();
    const start = selected.from ?? end - selected.minutes * 60000;
    return new URLSearchParams({from:new Date(start).toISOString(),to:new Date(end).toISOString()});
}
function chart(history) {
    const groups = new Map();
    for (const row of history.observations) {
        if (!groups.has(row.scanner_id)) groups.set(row.scanner_id,{name:row.scanner_id.replaceAll("<","&lt;"),type:"scatter",mode:"lines+markers",marker:{size:4},x:[],y:[]});
        const line = groups.get(row.scanner_id);
        line.x.push(new Date(row.observed_at)); line.y.push(row.rssi_dbm);
    }
    $("chart-note").textContent = history.observations_truncated ? "Показана выборка из 5000 наблюдений." : "";
    if (!groups.size) { window.Plotly?.purge($("chart")); $("chart-note").textContent = "За выбранный период наблюдений нет."; return; }
    if (!window.Plotly) { $("chart-note").textContent = "Не удалось загрузить библиотеку графика."; return; }
    return Plotly.react($("chart"),[...groups.values()],{height:310,margin:{l:55,r:20,t:15,b:55},
        xaxis:{title:{text:"Время"}},yaxis:{title:{text:"RSSI, дБм"}},legend:{orientation:"h"},uirevision:JSON.stringify(selected)},
        {responsive:true,displayModeBar:false});
}
async function load() {
    const base = "keys/" + encodeURIComponent(id);
    const [key, history, zones] = await Promise.all([api(base),api(base + "/history?" + interval()),api("zones")]);
    // У старых серверов нет начального состояния в ответе /history.
    const needAnchor = (!("initial_zone_id" in history) && !history.zone_changes.length) ||
        (!("initial_status" in history) && !history.status_changes.length);
    const pages = needAnchor ? await Promise.all([id,key.beacon_id].map(objectId =>
        api("events?" + new URLSearchParams({object_id:objectId,limit:500})))) : [];
    return [key, history, zones, keyStatistics(history,pages)];
}
function showStatistics(stats,names) {
    $("moves").textContent = stats.moves;
    $("losses").textContent = stats.losses;
    $("lost-time").textContent = duration(stats.lostMs);
    const times = [...stats.rooms].sort((a,b) => b[1]-a[1]).map(([zone,ms]) => [names.get(zone) ?? zone,ms]);
    for (const [label,ms] of [["Потеря сигнала",stats.lostMs],["Низкая уверенность",stats.unconfirmedMs],
        ["Ключ выключен",stats.inactiveMs],["Нет данных",stats.unknownMs]]) {
        if (ms) times.push([label,ms]);
    }
    table("room-time",["Комната / состояние","Время","Доля периода"],times.map(([name,ms]) => {
        const bar = el("progress"), share = ms / stats.totalMs;
        bar.max = 1; bar.value = share; bar.setAttribute("aria-label",name);
        const cell = el("span"); cell.append(bar,Math.round(share*100) + "%");
        return [name,duration(ms),cell];
    }),"Период ещё не наступил");
    $("period-stats").hidden = false;
}
if (!/^\d+$/.test(id ?? "")) $("notice").textContent = "Выберите ключ на странице «Ключи».";
else {
    const refresh = monitor(load, async ([key,history,zones,stats]) => {
        document.querySelector("h1").textContent = key.title;
        table("detail",["Маячок","Комната","Статус","Обнаружен","Уверенность","Примечание"],
            [[key.beacon_id,key.zone?.title,badge(key.status),seen(key.last_seen_at),confidence(key.confidence),key.note]]);
        const names = new Map(zones.map(z => [z.zone_id,z.title]));
        showStatistics(stats,names);
        $("raw-csv").href = observationsUrl({from:history.from,to:history.to,key_id:key.key_id});
        $("raw-csv").hidden = false;
        const changes = [...history.zone_changes.map(x => [x.at,"Комната",names.get(x.from_zone_id),names.get(x.to_zone_id)]),
            ...history.status_changes.map(x => [x.at,"Статус",labels[x.from],labels[x.to]])].sort((a,b) => b[0].localeCompare(a[0]));
        table("changes",["Время","Изменение","Было","Стало"],changes.map(([at,...rest]) => [seen(at),...rest]),"Изменений за период нет");
        await chart(history);
    });
    range.onsubmit = e => {
        e.preventDefault();
        if (period.value === "custom") {
            const from = Date.parse(range.elements.from.value), to = Date.parse(range.elements.to.value);
            if (!(from < to)) { range.elements.to.setCustomValidity("Конец периода должен быть позже начала"); range.reportValidity(); return; }
            selected = {from,to};
        } else selected = {minutes:Number(period.value)};
        refresh();
    };
}
