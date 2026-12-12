import {keyStatistics} from "./key-statistics.js";

// Доля времени с сигналом среди интервалов с известным состоянием.
export function availability({trackedMs,lostMs}) {
    return trackedMs > 0 ? (trackedMs - lostMs) / trackedMs : null;
}

export function summarize(report) {
    const rooms = new Map();
    const totals = {observations:0, packets:0, moves:0, losses:0, lostMs:0, trackedMs:0};
    const keys = report.keys.map(key => {
        const stats = keyStatistics({...key,from:report.from,to:report.to}, [], Date.parse(report.to));
        stats.trackedMs = stats.totalMs - stats.inactiveMs - stats.unknownMs;
        stats.observations = key.signals.reduce((sum,s) => sum + s.observations, 0);
        stats.packets = key.signals.reduce((sum,s) => sum + s.packets, 0);
        for (const field of Object.keys(totals)) totals[field] += stats[field];
        for (const id of new Set([...stats.rooms.keys(),...stats.visits.keys()])) {
            const room = rooms.get(id) ?? {id,visits:0,ms:0,keys:0};
            room.visits += stats.visits.get(id) ?? 0;
            room.ms += stats.rooms.get(id) ?? 0;
            room.keys++;
            rooms.set(id,room);
        }
        return {...key,stats};
    });
    const ranking = [...rooms.values()].sort((a,b) =>
        b.visits - a.visits || b.ms - a.ms || a.id.localeCompare(b.id));
    return {keys,ranking,totals,from:report.from,to:report.to};
}

// Часы суммируются по местному времени суток, дни идут в порядке календаря.
export function activity(summary, mode) {
    const hourly = mode === "hours";
    const buckets = new Map();
    function bucket(date) {
        if (hourly) return String(date.getHours()).padStart(2,"0") + ":00";
        return date.toLocaleDateString("ru-RU");
    }
    if (hourly) {
        for (let hour=0; hour<24; hour++) {
            buckets.set(String(hour).padStart(2,"0") + ":00", {moves:0,losses:0});
        }
    } else {
        const day = new Date(summary.from), end = Date.parse(summary.to);
        day.setHours(0,0,0,0);
        while (day.getTime() < end) {
            buckets.set(bucket(day),{moves:0,losses:0});
            day.setDate(day.getDate()+1);
        }
    }
    for (const {stats} of summary.keys) {
        for (const at of stats.movesAt) buckets.get(bucket(new Date(at))).moves++;
        for (const at of stats.lossesAt) buckets.get(bucket(new Date(at))).losses++;
    }
    return [...buckets].map(([label,counts]) => ({label,...counts}));
}

function csvCell(value) {
    let text = String(value ?? "");
    // Названия из справочника в электронных таблицах должны оставаться текстом.
    if (typeof value === "string" && /^\s*[=+@-]/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"','""') + '"';
}

export function summaryCsv(summary) {
    const rows = [["Начало UTC","Конец UTC","ID ключа","Ключ","Маячок","Наблюдения","Пакеты",
        "Перемещения","Потери","Без сигнала, с","С сигналом, %","Выключен, с","Нет данных, с"]];
    for (const key of summary.keys) {
        const s = key.stats, ratio = availability(s);
        rows.push([summary.from,summary.to,key.key_id,key.title,key.beacon_id,s.observations,
            s.packets,s.moves,s.losses,s.lostMs/1000,ratio == null ? "" : Math.round(ratio*1000)/10,
            s.inactiveMs/1000,s.unknownMs/1000]);
    }
    return "\ufeff" + rows.map(row => row.map(csvCell).join(";")).join("\r\n") + "\r\n";
}
