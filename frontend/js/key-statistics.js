// История периода упорядочена по времени и id. Если переходов этого типа
// не было, ищем последнее состояние до начала в журнале обоих идентификаторов.
function initial(changes, field, type, pages, start) {
    if (changes.length) return changes[0][field];
    let latest = null;
    for (const events of pages) {
        const event = events.find(e => e.event_type === type && Date.parse(e.created_at) < start);
        if (event && (!latest || event.created_at > latest.created_at ||
            (event.created_at === latest.created_at && event.id > latest.id))) latest = event;
    }
    if (!latest) return null;
    // Урезанная выборка может скрывать более свежий переход другого объекта.
    if (pages.some(events => {
        if (events.length < 500) return false;
        const oldest = events.at(-1);
        return oldest.created_at > latest.created_at ||
            (oldest.created_at === latest.created_at && oldest.id > latest.id);
    })) return null;
    const data = latest.payload ?? {};
    return type === "zone_changed"
        ? data.to_zone_id ?? data.new_zone_id ?? data.to ?? data.new
        : data.to ?? data.new_status ?? data.current ?? data.new_value;
}

const lost = status => status === "temporarily_lost" || status === "unconfirmed";

export function keyStatistics(history, pages = [], now = Date.now()) {
    const start = Date.parse(history.from);
    const end = Math.max(start, Math.min(now, Date.parse(history.to)));
    const rooms = new Map(), visits = new Map();
    const movesAt = [], lossesAt = [];
    let lostMs = 0, unconfirmedMs = 0, unknownMs = 0, inactiveMs = 0;
    // Конечный переход помогает восстановить состояние слева, но принадлежит
    // следующему периоду при подсчёте событий.
    const inRange = change => Date.parse(change.at) >= start && Date.parse(change.at) <= end;
    const zones = history.zone_changes.filter(inRange);
    const statuses = history.status_changes.filter(inRange);
    let zone = "initial_zone_id" in history ? history.initial_zone_id :
        initial(zones, "from_zone_id", "zone_changed", pages, start);
    let status = "initial_status" in history ? history.initial_status :
        initial(statuses, "from", "status_changed", pages, start);
    let cursor = start;
    function accrue(until) {
        const ms = until - cursor;
        if (ms > 0) {
            if (zone && status === "in_zone") rooms.set(zone, (rooms.get(zone) ?? 0) + ms);
            else if (lost(status)) lostMs += ms;
            else if (status === "low_confidence") unconfirmedMs += ms;
            else if (status === "inactive") inactiveMs += ms;
            else unknownMs += ms;
        }
        cursor = until;
    }
    const events = [...zones, ...statuses].sort((a,b) => Date.parse(a.at) - Date.parse(b.at));
    for (const change of events) {
        const at = Date.parse(change.at);
        if (at >= end) break;
        accrue(at);
        if ("to_zone_id" in change) {
            if (change.to_zone_id && change.from_zone_id !== change.to_zone_id) {
                visits.set(change.to_zone_id, (visits.get(change.to_zone_id) ?? 0) + 1);
                if (change.from_zone_id) movesAt.push(at);
            }
            zone = change.to_zone_id;
        } else {
            if (change.from && !lost(change.from) && lost(change.to)) lossesAt.push(at);
            status = change.to;
        }
    }
    accrue(end);
    return {rooms, visits, moves:movesAt.length, losses:lossesAt.length, movesAt, lossesAt,
        lostMs, unconfirmedMs, unknownMs, inactiveMs, totalMs:end-start};
}

export function duration(ms) {
    const seconds = Math.floor(ms / 1000);
    const hours = Math.floor(seconds / 3600), minutes = Math.floor(seconds / 60) % 60;
    return [hours && hours + " ч", minutes && minutes + " мин",
        (seconds % 60 || (!minutes && !hours)) && (seconds % 60) + " с"].filter(Boolean).join(" ");
}
