import test from "node:test";
import assert from "node:assert/strict";
import {keyStatistics,duration} from "../js/key-statistics.js";

const minute = 60000;
const at = n => new Date(Date.UTC(2026,0,1) + minute*n).toISOString();
const zone = (n,from,to) => ({at:at(n),from_zone_id:from,to_zone_id:to});
const status = (n,from,to) => ({at:at(n),from,to});
const hour = (zones=[],statuses=[]) => ({from:at(0),to:at(60),zone_changes:zones,status_changes:statuses});
const prior = (type,to,id) => ({id,event_type:type,created_at:at(-1),payload:{to}});

test("Время по комнатам, переход и один эпизод потери с двумя статусами", () => {
    const stats = keyStatistics(hour([zone(10,"a","b")],[
        status(20,"in_zone","low_confidence"), status(25,"low_confidence","temporarily_lost"),
        status(35,"temporarily_lost","unconfirmed"),status(45,"unconfirmed","in_zone")
    ]));
    assert.deepEqual([...stats.rooms],[["a",10*minute],["b",25*minute]]);
    assert.equal(stats.moves,1); assert.equal(stats.losses,1);
    assert.equal(stats.lostMs,20*minute); assert.equal(stats.unconfirmedMs,5*minute);
});
test("Потеря, начавшаяся раньше и продолжающаяся весь период", () => {
    const s = keyStatistics(hour(),[[prior("status_changed","temporarily_lost",1)]]);
    assert.equal(s.lostMs,60*minute); assert.equal(s.losses,0);
});
test("Постоянная комната при отсутствии переходов, включая прежние имена полей", () => {
    const s = keyStatistics(hour(),[[prior("zone_changed","a",2)],
        [{...prior("status_changed",null,1),payload:{new_status:"in_zone"}}]]);
    assert.equal(s.rooms.get("a"),60*minute); assert.equal(s.unknownMs,0);
});
test("Первое обнаружение, совпадающие времена и переход ровно на правой границе", () => {
    const s = keyStatistics(hour([zone(5,null,"a"),zone(60,"a","b")],
        [status(5,"no_data","in_zone"),status(60,"in_zone","temporarily_lost")]));
    assert.equal(s.moves,0); assert.equal(s.losses,0);
    assert.equal(s.rooms.get("a"),55*minute); assert.equal(s.unknownMs,5*minute);
});
test("Левая граница включена, будущая часть периода исключена", () => {
    const s = keyStatistics(hour([zone(0,"a","b")],[status(0,"in_zone","temporarily_lost")]),[],Date.parse(at(4)));
    assert.equal(s.moves,1); assert.equal(s.losses,1); assert.equal(s.lostMs,4*minute);
    assert.equal(keyStatistics(hour(),[],Date.parse(at(-2))).totalMs,0);
});
test("Без начального состояния время остаётся без данных", () => {
    const s = keyStatistics(hour()); assert.equal(s.unknownMs,60*minute);
    assert.equal(s.rooms.size,0); assert.equal(duration(0),"0 с");
    assert.equal(duration(3661000),"1 ч 1 мин 1 с");
});
test("Отключение и возобновление не считаются перемещением или потерей", () => {
    const s = keyStatistics(hour([zone(10,"a",null),zone(45,null,"b")],[
        status(10,"in_zone","inactive"),status(40,"inactive","no_data"),status(45,"no_data","in_zone")
    ]));
    assert.deepEqual([...s.rooms],[["a",10*minute],["b",15*minute]]);
    assert.equal(s.inactiveMs,30*minute);
    assert.equal(s.unknownMs,5*minute);
    assert.equal(s.losses,0); assert.equal(s.lostMs,0); assert.equal(s.moves,0);
});
test("Состояние на начало периода берётся из истории, даже если в журнале другая комната", () => {
    const pages = [[prior("zone_changed","a",1),prior("status_changed","in_zone",2)]];
    const inactive = keyStatistics({...hour(),initial_status:"inactive",initial_zone_id:null},pages);
    assert.equal(inactive.inactiveMs,60*minute); assert.equal(inactive.rooms.size,0);
    const active = keyStatistics({...hour(),initial_status:"in_zone",initial_zone_id:"b"},pages);
    assert.deepEqual([...active.rooms],[["b",60*minute]]);
});
test("Выключение завершает текущий эпизод потери сигнала", () => {
    const s = keyStatistics(hour([],[status(15,"temporarily_lost","inactive")]));
    assert.equal(s.lostMs,15*minute); assert.equal(s.losses,0);
    assert.equal(s.inactiveMs,45*minute);
});
