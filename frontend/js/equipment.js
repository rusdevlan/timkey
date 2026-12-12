import {duration} from "./key-statistics.js";

const descriptions = {
    offline: "Нет связи с платой",
    unknown: "Ожидаем первое сообщение",
    telemetry_stale: "Данные диагностики устарели",
    ble_stopped: "Сканирование BLE остановлено",
    weak_wifi: "Слабый сигнал Wi-Fi"
};

export function problems(board) {
    if (board.status !== "online") return [board.status];
    return board.alerts ?? [];
}

export function warningText(board) {
    return problems(board).map(code => descriptions[code] ?? code).join(" · ");
}

// Сравниваем только успешные опросы. Первое появление платы не вызывает оповещение.
export function alertChanges(previous, boards) {
    const before = new Map(previous.map(b => [b.scanner_id, b]));
    const changes = [];
    for (const board of boards) {
        const old = before.get(board.scanner_id);
        if (!old || board.status === "unknown") continue;
        const was = problems(old), current = problems(board);
        if (was.length === current.length && current.every(code => was.includes(code))) continue;
        if (!current.length && old.status === "unknown") continue;
        changes.push({id:board.scanner_id, title:board.title,
            text:warningText(board) || (board.telemetry ? "Показатели в норме" : "Связь восстановлена")});
    }
    return changes;
}

export function elapsed(seconds) {
    if (seconds == null) return "—";
    const days = Math.floor(seconds / 86400), rest = seconds % 86400;
    return [days && days + " д", (rest || !days) && duration(rest * 1000)].filter(Boolean).join(" ");
}

export function outageCause(source) {
    return ({status_topic:"Сообщение MQTT", timeout:"Тайм-аут связи"})[source] ?? "—";
}
