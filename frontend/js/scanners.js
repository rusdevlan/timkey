import {api} from "./api.js";
import {$,el,table,seen,badge,monitor} from "./common.js";
import {alertChanges,elapsed,outageCause,problems,warningText} from "./equipment.js";

const types = {zone_changed:"Смена комнаты",status_changed:"Смена статуса",scanner_online:"Плата в сети",scanner_offline:"Плата отключена",unknown_beacon:"Неизвестный маячок",invalid_message:"Ошибка сообщения"};
const notify = $("notify");
let notifications = false, previous = [];

if (window.isSecureContext && "Notification" in window) {
    notify.hidden = false;
    notify.onclick = async () => {
        try {
            notifications = !notifications && await Notification.requestPermission() === "granted";
            $("permission").textContent = notifications ? "Уведомления работают, пока эта страница открыта." :
                Notification.permission === "denied" ? "Уведомления запрещены в настройках браузера." : "";
        } catch {
            notifications = false;
            $("permission").textContent = "Браузер не поддерживает уведомления на этой странице.";
        }
        notify.setAttribute("aria-pressed",String(notifications));
        notify.textContent = notifications ? "Выключить уведомления" : "Включить уведомления";
    };
}

function showChanges(boards) {
    const changes = alertChanges(previous, boards);
    previous = boards;
    $("changes").textContent = changes.map(c => c.title+" — "+c.text).join(" • ");
    if (!notifications) return;
    for (const change of changes) {
        try {
            new Notification("ТимКлюч · "+change.title,{body:change.text,tag:"scanner-"+change.id});
        } catch {
            notifications = false;
            notify.hidden = true;
            $("permission").textContent = "Уведомления доступны только внутри панели.";
            break;
        }
    }
}

function wifi(value) {
    if (value == null) return "—";
    const line = el("span"), bars = el("span",null,"signal");
    bars.setAttribute("aria-hidden","true");
    [-100,-80,-70,-60].forEach((threshold,i) => {
        const bar = el("i",null,value >= threshold ? "filled" : "");
        bar.style.height = (4 + 3*i)+"px";
        bars.append(bar);
    });
    line.append(bars,value+" дБм");
    return line;
}

function boardCard(board) {
    const t = board.telemetry, issues = problems(board);
    const card = el("article",null,"board retro-inset"+(t?.stale ? " stale" : ""));
    const header = el("header"), location = el("div",null,"location");
    header.append(el("h3",board.title),badge(board.status));
    location.append(el("span",board.zone.title),el("code",board.scanner_id));
    const metrics = el("dl");
    function metric(label,value,code) {
        const pair = el("div"), data = el("dd",null,issues.includes(code) ? "warn" : "");
        data.append(value ?? "—");
        pair.append(el("dt",label),data);
        metrics.append(pair);
    }
    metric("Время работы",elapsed(t?.uptime_sec));
    metric("Сигнал Wi-Fi",wifi(t?.wifi_rssi_dbm),"weak_wifi");
    metric("Пакеты BLE",t?.ble_packets.toLocaleString("ru-RU"));
    const scanning = t?.stale ? "Было включено" : "Идёт";
    metric("Сканирование BLE",t ? (t.ble_scanning ? scanning : "Остановлено") : null,"ble_stopped");
    metric("Прошивка",t?.firmware_version);
    metric("Источник",t ? (t.source === "simulator" ? "Имитатор" : "ESP32") : null);
    const footer = el("footer");
    for (const [label,at] of [["Связь",board.last_seen_at],["Диагностика",t?.received_at]]) {
        footer.append(el("span",label+" · "+(at ? new Date(at).toLocaleString("ru-RU") : "—")));
    }
    const waiting = !t && board.status !== "offline";
    const text = warningText(board) || (waiting ? "Плата не передавала диагностику" : "Показатели в норме");
    const state = waiting ? "waiting" : board.status === "offline" ? "offline" : issues.length ? "issue" : "";
    const detail = t?.stale && board.status === "offline" ? " · Последние известные значения" : "";
    card.append(header,location,el("div",text+detail,"indicator "+state),metrics,footer);
    return card;
}

function render([boards,events]) {
    const online = boards.filter(b => b.status === "online").length;
    const affected = boards.filter(b => b.status !== "unknown" && problems(b).length).length;
    $("summary").textContent = "В сети "+online+" из "+boards.length+" · С предупреждениями "+affected;
    $("boards").replaceChildren(...(boards.length ? boards.map(boardCard) : [el("p","Платы не зарегистрированы","empty")]));
    showChanges(boards);
    table("outages",["Плата","Отключений","Простой","Самый долгий","Последнее отключение","Как обнаружено"],
        boards.map(b => {
            const o = b.outages;
            return [b.title,o?.disconnects,elapsed(o?.downtime_sec),elapsed(o?.longest_sec),
                seen(o?.last_disconnect_at),outageCause(o?.last_source)];
        }),"Платы не зарегистрированы");
    if (events === null) {
        $("events").textContent = "Журнал временно недоступен";
        return;
    }
    table("events",["Время","Событие","Объект","Подробности"],events.map(e => {
        const detail = e.event_type === "scanner_offline" ? outageCause(e.payload?.source) :
            e.event_type === "scanner_online" ? ({telemetry:"Диагностика",observation:"Наблюдение",
                status_topic:"Сообщение MQTT"})[e.payload?.source] : JSON.stringify(e.payload);
        return [seen(e.created_at),types[e.event_type] ?? e.event_type,e.object_id,detail];
    }),"Событий пока нет");
}

const refresh = monitor(() => Promise.all([
    api("scanners?hours="+$("period").value),api("events?limit=50").catch(() => null)
]), render);
$("period").onchange = () => {
    $("outages").textContent = "Загрузка…";
    refresh();
};
