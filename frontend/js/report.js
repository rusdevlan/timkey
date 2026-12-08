import {api} from "./api.js";
import {$,table,seen,badge,monitor,link} from "./common.js";
let minutes = 10;
const refresh = monitor(() => api("reports/missing?minutes=" + minutes), report => {
    table("missing",["Ключ","Статус","Последняя комната","Обнаружен","Отсутствует, мин"],
        report.keys.map(k => [link(k),badge(k.status),k.last_zone?.title,seen(k.last_seen_at),k.minutes_missing]),
        "Ключей вне покрытия нет");
});
$("filters").onsubmit = e => { e.preventDefault(); minutes = e.target.elements.minutes.valueAsNumber; refresh(); };
