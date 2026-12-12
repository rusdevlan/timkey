import test from "node:test";
import assert from "node:assert/strict";
import {rooms,upper,lower,hall,totalArea,roomForZone,homeSelection,projectFloor,
    matchesStatus,overview,boardState} from "../js/floor-plan.js";

const zone = (zone_id,title=zone_id,floor=2) => ({zone_id,title,floor});
const board = (zone,status="online") => ({zone,status});
const key = (zone,status="in_zone") => ({zone,status,active:status !== "inactive"});

test("Экспликация второго этажа. 33 уникальных помещения, площадь 1321 м²", () => {
    assert.equal(rooms.length,33);
    assert.equal(new Set(rooms.map(r => r.number)).size,33);
    assert.equal(new Set(rooms.map(r => r.zoneId)).size,33);
    assert.equal(totalArea,1321);
    assert.equal(hall.number,"217");
    assert.equal(hall.area,243.4);
    assert.equal(rooms.filter(r => r.kind === "stairs").length,3);
    assert.equal(rooms.filter(r => r.kind === "wc").length,6);
    for (const r of rooms) {
        assert.equal(roomForZone(zone(r.zoneId)),r);
        assert.equal(roomForZone(zone("custom",r.title)),r);
    }
});

test("216 расположен под 201. Порядок помещений по обе стороны коридора", () => {
    const numbers = row => row.flatMap(bay => bay.rooms.map(r => r.number)).join(" ");
    assert.equal(numbers(upper),"201 201а 202 Л1 203 204а 204б 204в 204 Л2 205 205а 205б 205в 206 206а Л3 207 208 208а");
    assert.equal(numbers(lower),"216 215 214а 214 213а 213 212 211 210а 210 209 209а");
    assert.equal(upper[0].rooms[0].area,58.6);
    assert.equal(lower[0].rooms[0].area,84.4);
    assert.equal(upper[1].rooms[0].title,"Кабинет 201а");
});

test("Код имеет приоритет. Совпадения по названию точные, этаж учитывается", () => {
    assert.equal(roomForZone(zone("z_201","Кабинет 216")).number,"201");
    assert.equal(roomForZone(zone("lab","Ауд. № 201А",null)).number,"201а");
    assert.equal(roomForZone(zone("z_204в")).number,"204в");
    assert.equal(roomForZone(zone("z_204b")).number,"204б");
    assert.equal(roomForZone(zone("Л1")).kind,"stairs");
    assert.equal(roomForZone(zone("lab","2010")),null);
    assert.equal(roomForZone(zone("z_201","Кабинет 201",1)),null);
    assert.equal(roomForZone(zone("z_corridor","Коридор",null)),null);
});

test("На плане отмечаются только подтверждённые ключи, в деталях доступна последняя зона", () => {
    const a=zone("z_201"), b=zone("z_216"), c=zone("z_storage","Вахта",1);
    const keys = [key(a),key(a,"low_confidence"),key(a,"inactive"),key(b,"temporarily_lost"),
        key(b,"unconfirmed"),key(null,"no_data"),key(c)];
    const boards = [board(a),board(a,"offline"),board(b,"unknown")];
    const data = projectFloor([a,b,c],keys,boards);
    assert.equal(data.plan.get("201").confirmed,1);
    assert.equal(data.plan.get("201").keys.length,2);
    assert.equal(data.plan.get("216").confirmed,0);
    assert.equal(data.plan.get("216").keys.length,2);
    assert.deepEqual(data.outside,[c]);
    assert.equal(boardState(data.plan.get("201").boards),"partial");
    assert.equal(boardState(data.plan.get("216").boards),"unknown");
    assert.equal(boardState([]),"none");
    assert.equal(boardState([board(b,"offline")]),"offline");
    assert.equal(boardState([board(b)]),"online");
    assert.deepEqual(overview(keys,boards),{total:7,active:6,inZone:2,low:1,lost:2,noData:1,online:1,boards:3});
    assert.deepEqual(keys.filter(k => matchesStatus(k,"lost")),keys.slice(3,5));
});

test("Домашний стенд показывает две разные зоны с платами и не меняет исходные данные", () => {
    const a=zone("home1","Кухня",1), b=zone("home2","Комната",1), c=zone("z_201");
    const zones=[c,a,b], boards=[board(a),board(a),board(b)], keys=[key(a),key(b)];
    const snapshot=JSON.stringify({zones,boards,keys});
    const initial=homeSelection(zones,boards);
    assert.deepEqual(initial,{"201":"home1","216":"home2"});
    const swapped=homeSelection(zones,boards,{"201":"home2","216":"home1"});
    const data=projectFloor(zones,keys,boards,swapped);
    assert.equal(data.plan.get("216").boards.length,2);
    assert.equal(data.plan.get("201").keys[0],keys[1]);
    assert.deepEqual(data.outside,[c]);
    assert.equal(JSON.stringify({zones,boards,keys}),snapshot);
    assert.equal(projectFloor(zones,keys,boards).plan.get("201").confirmed,0);
});

test("Пустой стенд и одна зона не дают вымышленных показаний", () => {
    const a=zone("home");
    assert.deepEqual(homeSelection([],[]),{"201":"","216":""});
    assert.deepEqual(homeSelection([a],[board(a)],{"201":"home","216":"missing"}),{"201":"home","216":""});
    const floor=projectFloor([],[],[]);
    assert.equal(floor.plan.size,33);
    assert.ok([...floor.plan.values()].every(cell => cell.confirmed === 0 && !cell.boards.length));
});
