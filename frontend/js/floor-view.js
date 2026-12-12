import {$,el,choices,labels,link} from "./common.js";
import {rooms,upper,lower,hall,totalArea,areaLabel,projectFloor,boardState,homeSelection} from "./floor-plan.js";

const storageKey = "timkey.homeFloor";
const slots = ["201","216"];

function action(title,href) {
    const a = el("a",title,"retro-btn");
    a.href = href;
    return a;
}

function roomInfo(cell,home) {
    const {room,zones,keys,boards} = cell;
    const title = el("strong",room.title);
    const actions = el("div",null,"room-actions");
    const devices = el("div",null,"room-devices");
    const description = home ? "Домашний стенд" : "Этаж 2";
    if (zones.length) {
        for (const zone of zones) {
            devices.append(el("span",zone.title+" · "+zone.zone_id));
            const query = "?zone="+encodeURIComponent(zone.zone_id);
            if (!home) {
                const suffix = zones.length > 1 ? " · "+zone.zone_id : "";
                actions.append(action("Назначить плату"+suffix,"admin.html"+query+"#assign"));
            }
        }
        if (!home && zones.length === 1) {
            actions.append(action("Новая плата","admin.html?zone="+encodeURIComponent(zones[0].zone_id)+"#new-board"));
        }
        for (const b of boards) {
            const item = el("span",b.title+" · "+labels[b.status],"badge "+b.status);
            item.title = b.scanner_id;
            devices.append(item);
        }
        if (!boards.length) devices.append(el("span","Нет назначенных плат"));
        for (const key of keys) {
            const item = el("span");
            item.append(link(key),key.status === "in_zone" ? "" :
                " · последняя зона, "+(labels[key.status] ?? key.status).toLowerCase());
            devices.append(item);
        }
        if (!keys.length) devices.append(el("span","Ключей нет"));
        actions.append(action("К реестру","#registry"));
    } else if (home) {
        devices.append(el("span","В режиме стенда выберите зоны для 201 и 216 в настройках над планом."));
    } else {
        devices.append(el("span","Помещение ещё не добавлено в справочник."));
        actions.append(action("Добавить помещение","admin.html?room="+encodeURIComponent(room.number)+"#zone-form"));
    }
    const clear = el("button","Снять выбор","retro-btn");
    clear.onclick = () => { $("jump").value = ""; $("jump").dispatchEvent(new Event("change")); $("jump").focus(); };
    actions.append(clear);
    return [title,el("span",areaLabel(room.area)+" · "+description),actions,devices];
}

export function createFloor(onSelect) {
    const buttons = new Map(), home = $("home");
    let selected = "", zones = [], keys = [], boards = [], projection, selection = null;
    let lastDetails = "", loaded = false;
    // Условные назначения существуют только в этой вкладке браузера.
    try {
        const saved = JSON.parse(sessionStorage.getItem(storageKey));
        if (saved && slots.every(n => typeof saved[n] === "string")) selection = saved;
        home.checked = Boolean(selection);
    } catch { home.checked = false; }

    function tile(room) {
        const button = el("button",null,"room "+room.kind);
        button.type = "button";
        button.dataset.room = room.number;
        const lamp = el("span",null,"lamp"), count = el("span",null,"count");
        lamp.hidden = count.hidden = true;
        button.append(el("span",room === hall ? "217 · Коридор" : room.number,"number"),lamp,count);
        button.onclick = () => choose(selected === room.number ? "" : room.number);
        buttons.set(room.number,{button,lamp,count});
        return button;
    }
    function wing(bays,name) {
        const row = el("div",null,"wing "+name);
        row.style.gridTemplateColumns = bays.map(b => b.width+"fr").join(" ");
        for (const bay of bays) {
            const group = el("div",null,"bay");
            group.append(...bay.rooms.map(tile));
            row.append(group);
        }
        return row;
    }
    $("floor-plan").append(wing(upper,"upper"),tile(hall),wing(lower,"lower"));
    $("floor-info").textContent = rooms.length+" помещения · "+areaLabel(totalArea);
    choices($("jump"),rooms.map(r => [r.number,r.title]),"Все помещения");

    function centerRoom() {
        const button = buttons.get(selected)?.button;
        if (!button) return;
        const paper = $("paper"), box = button.getBoundingClientRect();
        paper.scrollLeft += box.left - paper.getBoundingClientRect().left + (box.width-paper.clientWidth)/2;
    }
    function choose(number,center=false) {
        selected = number;
        const zonesHere = projection?.plan.get(number)?.zones ?? [];
        onSelect(zonesHere.length === 1 ? zonesHere[0].zone_id : "");
        drawSelection();
        if (center) centerRoom();
    }
    function drawSelection() {
        $("jump").value = selected;
        for (const [id,{button}] of buttons) button.setAttribute("aria-pressed",String(id === selected));
        const cell = projection?.plan.get(selected);
        const details = $("room-details");
        if (!cell) {
            lastDetails = "";
            const text = "Выберите помещение на схеме или в списке, чтобы увидеть его площадь, платы и ключи.";
            if (details.textContent !== text) details.textContent = text;
            return;
        }
        if (!loaded) {
            details.textContent = cell.room.title+" · "+areaLabel(cell.room.area)+" · Данные сервера пока не получены";
            return;
        }
        // Не сбрасывать фокус ссылки при фоновом обновлении.
        const signature = JSON.stringify([home.checked,selected,cell.zones,
            cell.keys.map(k => [k.key_id,k.title,k.status]),
            cell.boards.map(b => [b.scanner_id,b.title,b.status])]);
        if (lastDetails !== signature) {
            details.replaceChildren(...roomInfo(cell,home.checked));
            lastDetails = signature;
        }
    }
    function render() {
        $("home-options").hidden = !home.checked || !loaded;
        if (home.checked && loaded) {
            selection = homeSelection(zones,boards,selection);
            const options = zones.map(z => {
                const ids = boards.filter(b => b.zone.zone_id === z.zone_id).map(b => b.scanner_id);
                return [z.zone_id,z.title+" · "+z.zone_id+" · "+(ids.join(", ") || "без плат")];
            });
            for (const number of slots) {
                const select = $("home"+number);
                choices(select,options,selection[number] ? undefined : "Нужна ещё одна зона");
                select.value = selection[number];
                select.disabled = zones.length < 2;
            }
        }
        projection = projectFloor(zones,keys,boards,home.checked ? selection : null);
        let covered = 0;
        for (const [number,cell] of projection.plan) {
            const {button,lamp,count} = buttons.get(number);
            const state = boardState(cell.boards);
            const online = cell.boards.filter(b => b.status === "online").length;
            if (online) covered++;
            button.classList.toggle("bound",cell.zones.length > 0);
            button.classList.toggle("occupied",cell.confirmed > 0);
            lamp.hidden = !cell.boards.length;
            lamp.className = "lamp "+state;
            count.hidden = !cell.confirmed;
            count.textContent = cell.confirmed;
            const description = [cell.room.title,areaLabel(cell.room.area),
                ...cell.zones.map(z => z.title),"Плат в сети: "+online+" из "+cell.boards.length,
                "Ключей в зоне: "+cell.confirmed].join(" · ");
            button.title = description;
            button.setAttribute("aria-label",description);
        }
        $("coverage").textContent = loaded ? "Помещений с платой в сети: "+covered : "";
        $("other-zones").hidden = !projection.outside.length;
        $("outside-title").textContent = "Зоны вне плана ("+projection.outside.length+")";
        $("rooms").replaceChildren(...projection.outside.map(zone => {
            const button = el("button",zone.title,"retro-btn");
            button.append(el("small","Плат: "+zone.scanners_count+" · Ключей: "+zone.keys_count));
            button.onclick = () => {
                selected = "";
                drawSelection();
                onSelect(zone.zone_id);
                $("zone").focus();
            };
            return button;
        }));
        drawSelection();
    }
    function changeMode() {
        selected = "";
        render();
        onSelect("");
        try {
            if (home.checked) sessionStorage.setItem(storageKey,JSON.stringify(selection));
            else sessionStorage.removeItem(storageKey);
        } catch { /* Без хранилища режим действует до перезагрузки. */ }
    }
    for (const number of slots) {
        const input = $("home"+number);
        input.onchange = () => {
            const other = number === "201" ? "216" : "201";
            if (selection[other] === input.value) selection[other] = selection[number];
            selection[number] = input.value;
            changeMode();
        };
    }
    home.onchange = changeMode;
    home.disabled = true;
    $("jump").onchange = () => choose($("jump").value,true);
    $("zoom").onclick = () => {
        const large = $("floor-plan").classList.toggle("large");
        $("zoom").setAttribute("aria-pressed",String(large));
        $("zoom").textContent = large ? "Обычный размер" : "Крупнее";
        centerRoom();
    };
    render();
    return {
        update(allZones,allKeys,allBoards) {
            loaded = true;
            home.disabled = false;
            zones = allZones;
            keys = allKeys;
            boards = allBoards;
            render();
            if (selected) {
                const mapped = projection.plan.get(selected).zones;
                if (!mapped.some(z => z.zone_id === $("zone").value)) {
                    onSelect(mapped.length === 1 ? mapped[0].zone_id : "");
                }
            }
        },
        showZone(zoneId) {
            selected = projection.byZone.get(zoneId)?.room.number ?? "";
            drawSelection();
            centerRoom();
        },
        matches(key) {
            return !selected || projection.byZone.get(key.zone?.zone_id)?.room.number === selected;
        },
        selectedRoom() { return selected; }
    };
}
