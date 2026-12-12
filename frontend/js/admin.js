import {api} from "./api.js";
import {$,el,table,link,choices,monitor} from "./common.js";
import {rooms as planRooms,roomForZone,areaLabel} from "./floor-plan.js";

const keyForm = $("key-form"), fields = keyForm.elements;
const zoneFields = $("zone-form").elements;
const params = new URLSearchParams(location.search);
const initialRoom = params.get("room");
let targetZone = params.get("zone");
let newBoardZone = targetZone;
let firstLoad = true;
let keys = [], boards = [];

function fillZone() {
    const room = planRooms.find(r => r.number === $("plan-room").value);
    zoneFields.zone_id.value = room?.zoneId ?? "";
    zoneFields.title.value = room?.title ?? "";
    zoneFields.floor.value = room ? 2 : "";
    zoneFields.zone_id.readOnly = zoneFields.floor.readOnly = Boolean(room);
    zoneFields.zone_id.setCustomValidity("");
    $("zone-form").querySelector("output").value = "";
}
$("plan-room").onchange = fillZone;

function editKey() {
    const key = keys.find(k => String(k.key_id) === $("edit").value);
    fields.title.value = key?.title ?? "";
    fields.beacon_id.value = key?.beacon_id ?? "";
    fields.note.value = key?.note ?? "";
    fields.active.checked = key?.active ?? true;
    fields.active.disabled = !key;
    keyForm.querySelector("output").value = "";
    for (const field of [fields.title,fields.beacon_id,fields.note]) field.setCustomValidity("");
}
$("edit").onchange = editKey;
function currentRoom() {
    $("room").value = targetZone ?? boards.find(b => b.scanner_id === $("board").value)?.zone.zone_id ?? "";
}
$("board").onchange = currentRoom;
$("room").onchange = () => { targetZone = null; };
for (const id of ["room","board","new-room"]) $(id).required = true;

const refresh = monitor(() => Promise.all([api("keys"),api("zones"),api("scanners")]), ([allKeys,zones,allBoards]) => {
    keys = allKeys; boards = allBoards;
    const prevBoard = $("board").value;
    choices($("edit"),keys.map(k => [k.key_id,k.title + " · " + k.beacon_id]),"Новый ключ");
    choices($("board"),boards.map(b => [b.scanner_id,b.title + " · " + b.scanner_id]));
    const rooms = zones.map(z => [z.zone_id,z.title + " · " + z.zone_id]);
    choices($("room"),rooms); choices($("new-room"),rooms);
    const registered = new Set(zones.map(z => roomForZone(z)?.number));
    const available = planRooms.filter(r => !registered.has(r.number) && !zones.some(z => z.zone_id === r.zoneId));
    const previousRoom = $("plan-room").value;
    choices($("plan-room"),available.map(r => [r.number,r.title+" · "+areaLabel(r.area)]),"Другая комната");
    if (previousRoom && !$("plan-room").value && zoneFields.zone_id.readOnly) fillZone();
    if (firstLoad && initialRoom && available.some(r => r.number === initialRoom)) {
        $("plan-room").value = initialRoom;
        fillZone();
    }
    if (targetZone && !zones.some(z => z.zone_id === targetZone)) targetZone = null;
    if (firstLoad || $("board").value !== prevBoard || targetZone) currentRoom();
    if (newBoardZone && zones.some(z => z.zone_id === newBoardZone)) $("new-room").value = newBoardZone;
    newBoardZone = null;
    firstLoad = false;
    table("registry",["Ключ","Маячок","Активность","Примечание","Действие"],keys.map(k => {
        const edit = el("button","Изменить","retro-btn");
        edit.onclick = () => { $("edit").value = String(k.key_id); editKey(); fields.title.focus(); };
        return [link(k),k.beacon_id,k.active ? "Активен" : "Выключен",k.note,edit];
    }),"Ключи не зарегистрированы");
    table("assignments",["Комната","Код","Этаж","Назначенные платы"],zones.map(z => [
        z.title,z.zone_id,z.floor,boards.filter(b => b.zone.zone_id === z.zone_id).map(b => b.title + " (" + b.scanner_id + ")").join(", ") || "Плат нет"
    ]),"Комнаты не зарегистрированы");
});

function handle(id, save, conflictField) {
    const form = $(id), output = form.querySelector("output");
    form.addEventListener("input", e => {
        e.target.setCustomValidity?.("");
        output.value = "";
    });
    form.onsubmit = async e => {
        e.preventDefault();
        if (form.dataset.busy) return;
        form.dataset.busy = "1";
        const button = form.querySelector("button");
        button.disabled = true;
        output.value = "Сохранение…";
        try {
            output.value = await save(form.elements);
            await refresh();
        } catch (error) {
            const issue = error.fields?.[0];
            const name = issue?.loc?.at(-1) ?? (error.status === 409 ? conflictField : null);
            const message = issue?.msg ?? (error.status ? error.message : "Не удалось подтвердить сохранение. Проверьте список перед повтором.");
            output.value = message;
            const field = name && form.elements.namedItem(name);
            if (field) { field.setCustomValidity(message); field.reportValidity(); }
        } finally { button.disabled = false; delete form.dataset.busy; }
    };
}

handle("key-form", async f => {
    const id = f.edit.value;
    const data = {title:f.title.value.trim(),beacon_id:f.beacon_id.value.trim(),note:f.note.value.trim() || null};
    if (id) data.active = f.active.checked;
    const key = await api(id ? "keys/" + encodeURIComponent(id) : "keys", id ? "PUT" : "POST", data);
    if (!id) { keyForm.reset(); editKey(); }
    return "Сохранён ключ «" + key.title + "».";
},"beacon_id");
handle("zone-form", async f => {
    const zone = await api("zones","POST",{zone_id:f.zone_id.value.trim(),title:f.title.value.trim(),floor:f.floor.value ? f.floor.valueAsNumber : null});
    if ($("plan-room").value) {
        newBoardZone = targetZone = zone.zone_id;
    }
    $("zone-form").reset();
    fillZone();
    return "Добавлена комната «" + zone.title + "».";
},"zone_id");
handle("new-board", async f => {
    const board = await api("scanners","POST",{scanner_id:f.scanner_id.value.trim(),title:f.title.value.trim(),zone_id:$("new-room").value});
    $("new-board").reset();
    return "Зарегистрирована плата " + board.scanner_id + ".";
},"scanner_id");
handle("assign", async () => {
    const board = await api("scanners/" + encodeURIComponent($("board").value),"PUT",{zone_id:$("room").value});
    targetZone = null;
    return board.scanner_id + " — " + board.zone.title + ".";
});
