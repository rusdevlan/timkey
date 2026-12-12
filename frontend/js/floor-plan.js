// Ширины следуют перегородкам на плане, площади взяты из экспликации.
// Три части каждого санитарного блока показаны условно, сверху вниз.
const suffixes = {а:"a", б:"b", в:"v", л:"l"};
const roomCode = value => value.toLowerCase().replace(/[абвл]/g, c => suffixes[c]);
const titles = {office:"Кабинет", stairs:"Лестница", wc:"Туалет", hall:"Коридор"};

function room(number, area, kind="office") {
    return {number,area,kind,title:titles[kind]+" "+number,zoneId:"z_"+roomCode(number)};
}
function bay(width,number,area,kind) {
    return {width,rooms:[room(number,area,kind)]};
}
function toilets(number,areas) {
    return {width:50,rooms:areas.map((area,i) => room(number+"абв"[i],area,"wc"))};
}

export const upper = [
    bay(118,"201",58.6), bay(45,"201а",21), bay(41,"202",18.7), bay(37,"Л1",15.9,"stairs"),
    bay(158,"203",79), toilets("204",[8.7,6.5,2.7]), bay(80,"204",40.9),
    bay(38,"Л2",16.2,"stairs"), bay(81,"205",40.5), toilets("205",[9,6.6,3]),
    bay(47,"206",22.4), bay(108,"206а",56.7), bay(42,"Л3",16.4,"stairs"),
    bay(39,"207",18.4), bay(116,"208",57.3), bay(48,"208а",22.8)
];
export const hall = room("217",243.4,"hall");
export const lower = [
    bay(165,"216",84.4), bay(82,"215",41.8), bay(117,"214а",58.6), bay(40,"214",21.2),
    bay(114,"213а",60), bay(45,"213",23.1), bay(121,"212",62.3), bay(37,"211",18.4),
    bay(47,"210а",23.8), bay(148,"210",79.3), bay(115,"209",59.6), bay(50,"209а",23.8)
];
export const rooms = [...upper,...lower].flatMap(bay => bay.rooms).concat(hall)
    .sort((a,b) => a.number.localeCompare(b.number,"ru",{numeric:true}));
export const totalArea = rooms.reduce((sum,r) => sum + Math.round(r.area*10),0)/10;
export const areaLabel = area => area.toLocaleString("ru-RU",{minimumFractionDigits:1})+" м²";
const codes = new Map(rooms.map(r => [roomCode(r.number),r]));

export function roomForZone(zone) {
    if (zone.floor != null && zone.floor !== 2) return null;
    const id = roomCode(zone.zone_id.trim()).replace(/^z_/,"");
    // Учитываем уже заведённые кабинеты, но «201» не совпадает с «201а» или «2010».
    const name = zone.title.trim().replace(/^(кабинет|аудитория|комната|туалет|коридор|лестница|ауд\.?|каб\.?)?\s*№?\s*/i,"");
    return codes.get(id) ?? codes.get(roomCode(name)) ?? null;
}

export function homeSelection(zones,boards,previous=null) {
    const ids = new Set(zones.map(z => z.zone_id));
    const options = [...new Set([...boards.map(b => b.zone.zone_id),...ids])].filter(id => ids.has(id));
    const first = ids.has(previous?.["201"]) ? previous["201"] : options[0];
    const second = ids.has(previous?.["216"]) && previous["216"] !== first ?
        previous["216"] : options.find(id => id !== first);
    return {"201":first ?? "", "216":second ?? ""};
}

export function projectFloor(zones,keys,boards,home=null) {
    const plan = new Map(rooms.map(r => [r.number,{room:r,zones:[],boards:[],keys:[],confirmed:0}]));
    const byZone = new Map(), outside = [];
    for (const zone of zones) {
        const number = home ? Object.keys(home).find(n => home[n] === zone.zone_id) : roomForZone(zone)?.number;
        const cell = plan.get(number);
        if (!cell) { outside.push(zone); continue; }
        byZone.set(zone.zone_id,cell);
        cell.zones.push(zone);
    }
    for (const board of boards) byZone.get(board.zone.zone_id)?.boards.push(board);
    for (const key of keys) {
        const cell = byZone.get(key.zone?.zone_id);
        if (!cell || !key.active) continue;
        cell.keys.push(key);
        if (key.status === "in_zone") cell.confirmed++;
    }
    return {plan,byZone,outside};
}

export function matchesStatus(key,status) {
    if (status === "lost") return key.status === "temporarily_lost" || key.status === "unconfirmed";
    return !status || key.status === status;
}

export function overview(keys,boards) {
    const active = keys.filter(k => k.active);
    const count = status => active.filter(k => matchesStatus(k,status)).length;
    return {total:keys.length, active:active.length, inZone:count("in_zone"), low:count("low_confidence"),
        lost:count("lost"), noData:count("no_data"), online:boards.filter(b => b.status === "online").length,
        boards:boards.length};
}

export function boardState(boards) {
    if (!boards.length) return "none";
    if (boards.every(b => b.status === "online")) return "online";
    if (boards.some(b => b.status === "online")) return "partial";
    return boards.some(b => b.status === "offline") ? "offline" : "unknown";
}
