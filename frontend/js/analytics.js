import {api,observationsUrl} from "./api.js";
import {$,el,table,choices,link} from "./common.js";
import {duration} from "./key-statistics.js";
import {activity,availability,summarize,summaryCsv} from "./analytics-data.js";

const form = $("filters"), period = $("period"), key = $("key");
const {from,to} = form.elements;
const number = n => n.toLocaleString("ru-RU",{maximumFractionDigits:2});
const percent = row => availability(row) == null ? "—" :
    availability(row).toLocaleString("ru-RU",{style:"percent",maximumFractionDigits:1});
let summary, grouping = "hours";

function localInput(date) {
    return new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,16);
}
period.onchange = () => {
    const custom = period.value === "custom";
    for (const field of [from,to]) {
        field.parentElement.hidden = !custom;
        field.disabled = !custom;
        field.required = custom;
    }
    if (custom && !from.value) {
        from.value = localInput(new Date(Date.now()-86400000));
        to.value = localInput(new Date());
    }
};
form.oninput = () => {
    from.setCustomValidity("");
    to.setCustomValidity("");
    if (summary) {
        $("actions").hidden = true;
        $("notice").textContent = "Параметры изменены. Нажмите «Сформировать», чтобы обновить отчёт.";
    }
};

function drawActivity(mode) {
    grouping = mode;
    const hourly = mode === "hours", bins = activity(summary,mode);
    for (const id of ["hours","days"]) $(id).setAttribute("aria-pressed",String(id === mode));
    table("counts",[hourly ? "Час" : "Дата","Перемещения","Потери"],
        bins.map(b => [b.label,b.moves,b.losses]), "За период нет событий");
    $("chart-note").textContent = hourly ? "Для каждого часа показана сумма событий за все выбранные дни." :
        "События по местным календарным дням.";
    if (!window.Plotly || (!summary.totals.moves && !summary.totals.losses)) {
        window.Plotly?.purge($("chart"));
        $("chart").replaceChildren(el("p",!window.Plotly ? "График недоступен. Данные есть в таблице ниже." :
            "За этот период перемещений и новых потерь сигнала не было.", "empty"));
        return;
    }
    $("chart").querySelector(".empty")?.remove();
    const traces = [["moves","Перемещения","#174f99"],["losses","Потери сигнала","#b44c1f"]]
        .map(([field,name,color]) => ({type:"bar", name, x:bins.map(b => b.label),
            y:bins.map(b => b[field]),marker:{color},hovertemplate:"%{x} · %{y}<extra>"+name+"</extra>"}));
    return Plotly.react($("chart"),traces,{
        height:230, margin:{l:36,r:12,t:8,b:48}, barmode:"group",
        xaxis:{type:"category",nticks:hourly ? 8 : 7,automargin:true},
        yaxis:{rangemode:"tozero",tickformat:"d",minallowed:0,
            dtick:Math.max(1,Math.ceil(bins.reduce((m,b) => Math.max(m,b.moves,b.losses),0)/5))},
        font:{family:"Tahoma, sans-serif",size:12},legend:{orientation:"h",y:-0.25}
    },{responsive:true,displayModeBar:false});
}

function render(report,zones) {
    summary = summarize(report);
    const {keys,ranking,totals} = summary;
    const names = new Map(zones.map(z => [z.zone_id,z.title]));
    const when = value => new Date(value).toLocaleString("ru-RU");
    $("interval").textContent = when(report.from) + " — " + when(report.to) +
        " · " + Intl.DateTimeFormat().resolvedOptions().timeZone + " · " +
        (key.value ? key.selectedOptions[0].text : "Все ключи (" + keys.length + ")");
    $("observations").textContent = number(totals.observations);
    $("moves").textContent = number(totals.moves);
    $("losses").textContent = number(totals.losses);
    $("lost-time").textContent = duration(totals.lostMs);
    $("availability").textContent = percent(totals);
    table("ranking",["Комната","Входы","Ключи","Время"],ranking.map(room => {
        const title = names.get(room.id) ?? room.id;
        const count = el("span",number(room.visits)), bar = el("progress");
        bar.max = ranking[0].visits || 1;
        bar.value = room.visits;
        bar.setAttribute("aria-label","Входы в комнату " + title);
        count.append(bar);
        return [title,count,room.keys,duration(room.ms)];
    }),"Подтверждённых комнат за период нет");
    table("keys",["Ключ","Наблюдения","Перемещения","Потери","Без сигнала","С сигналом","Выключен","Нет данных"],
        keys.map(k => {
            const s = k.stats, cell = el("div");
            cell.append(link(k),el("small",k.beacon_id));
            return [cell,number(s.observations),s.moves,s.losses,duration(s.lostMs),percent(s),
                duration(s.inactiveMs),duration(s.unknownMs)];
        }),"Ключи ещё не зарегистрированы");
    table("signals",["Ключ","Сканер","Наблюдения","Пакеты","Мин. RSSI","Средний RSSI","Макс. RSSI","Разброс, дБ"],
        keys.flatMap(k => k.signals.map(s => {
            const scanner = el("div",s.scanner_title);
            scanner.append(el("small",s.scanner_id));
            return [link(k),scanner,number(s.observations),number(s.packets),s.min_dbm,
                number(s.mean_dbm),s.max_dbm,s.stddev_dbm == null ? null : number(s.stddev_dbm)];
        })), "За выбранный период сканеры не передавали наблюдений");
    $("summary").hidden = $("results").hidden = false;
    return drawActivity(Date.parse(report.to)-Date.parse(report.from) > 86400000 ? "days" : "hours");
}

async function build() {
    const now = Date.now(), custom = period.value === "custom";
    const start = custom ? Date.parse(from.value) : now - Number(period.value)*3600000;
    const end = custom ? Date.parse(to.value) : now;
    if (!(start < end)) to.setCustomValidity("Конец периода должен быть позже начала");
    else if (start >= now) from.setCustomValidity("Период ещё не наступил");
    if (!form.reportValidity()) return;
    const params = new URLSearchParams({
        from:new Date(start).toISOString(),to:new Date(Math.min(now,end)).toISOString()
    });
    if (key.value) params.set("key_id",key.value);
    $("actions").hidden = true;
    $("notice").textContent = "Формируем отчёт…";
    for (const field of [period,key,from,to,$("build")]) field.disabled = true;
    try {
        const [report,zones] = await Promise.all([api("reports/analytics?" + params),api("zones")]);
        if (!key.value) choices(key,report.keys.map(k => [k.key_id,k.title + " · " + k.beacon_id]),"Все ключи");
        await render(report,zones);
        $("updated").textContent = "Сформирован в " + new Date().toLocaleTimeString("ru-RU");
        $("raw-csv").href = observationsUrl(params);
        $("actions").hidden = false;
        $("notice").textContent = end > now ? "Будущая часть периода исключена из отчёта." : "";
    } catch (error) {
        $("notice").textContent = error.status ? error.message :
            "Не удалось сформировать отчёт. Проверьте соединение и повторите запрос.";
    } finally {
        for (const field of [period,key,$("build")]) field.disabled = false;
        period.onchange();
    }
}

form.onsubmit = event => { event.preventDefault(); build(); };
for (const mode of ["hours","days"]) $(mode).onclick = () => {
    if (grouping !== mode) drawActivity(mode);
};
$("print").onclick = () => window.print();
$("summary-csv").onclick = () => {
    const url = URL.createObjectURL(new Blob([summaryCsv(summary)],{type:"text/csv;charset=utf-8"}));
    const a = el("a");
    a.download = "timkey_" + summary.from.slice(0,10) + "_" + summary.to.slice(0,10) + ".csv";
    a.href = url;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url),1000);
};
period.onchange();
build();
