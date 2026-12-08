import {api} from "./api.js";
import {table,seen,badge,monitor} from "./common.js";
const types = {zone_changed:"Смена комнаты",status_changed:"Смена статуса",scanner_online:"Плата в сети",scanner_offline:"Плата отключена",unknown_beacon:"Неизвестный маячок",invalid_message:"Ошибка сообщения"};
monitor(() => Promise.all([api("scanners"),api("events?limit=50")]), ([boards,events]) => {
    table("boards",["Плата","Идентификатор","Комната","Статус","Последнее сообщение"],
        boards.map(b => [b.title,b.scanner_id,b.zone.title,badge(b.status),seen(b.last_seen_at)]),"Платы не зарегистрированы");
    table("events",["Время","Событие","Объект","Подробности"],events.map(e =>
        [seen(e.created_at),types[e.event_type] ?? e.event_type,e.object_id,JSON.stringify(e.payload)]),"Событий пока нет");
});
