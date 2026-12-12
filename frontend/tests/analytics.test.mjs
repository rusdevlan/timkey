import test from "node:test";
import assert from "node:assert/strict";
import {activity,availability,summarize,summaryCsv} from "../js/analytics-data.js";
import {observationsUrl} from "../js/api.js";

const minute = 60000;
// Полночь местного времени делит период на два календарных дня.
const at = n => new Date(new Date(2026,0,1,23,30).getTime() + n*minute).toISOString();
const zone = (n,from,to) => ({at:at(n),from_zone_id:from,to_zone_id:to});
const status = (n,from,to) => ({at:at(n),from,to});
const key = (n,fields) => ({
    key_id:n, title:"Ключ "+n, beacon_id:"bcn-1-"+n, initial_zone_id:null, initial_status:"no_data",
    zone_changes:[],status_changes:[],signals:[],...fields
});
const report = (...keys) => ({from:at(0),to:at(60),keys});

test("Два ключа и две платы. Входы, перемещения и суммарное время считаются отдельно", () => {
    const data = summarize(report(
        key(1,{initial_status:"in_zone",initial_zone_id:"a",zone_changes:[
            zone(10,"a","b"),zone(20,"b","a"),zone(25,"a","b")
        ],signals:[{observations:3,packets:9},{observations:6,packets:12}]}),
        key(2,{zone_changes:[zone(5,null,"b")],status_changes:[status(5,"no_data","in_zone")],
            signals:[{observations:7,packets:16}]})
    ));
    assert.deepEqual(data.ranking,[
        {id:"b",visits:3,ms:100*minute,keys:2},
        {id:"a",visits:1,ms:15*minute,keys:1}
    ]);
    assert.equal(data.totals.observations,16);
    assert.equal(data.totals.packets,37);
    assert.equal(data.totals.moves,3);
    assert.equal(availability(data.totals),1);
});

test("Время с сигналом взвешивается по длительности и исключает отключение и отсутствие данных", () => {
    const data = summarize(report(
        key(1,{initial_status:"temporarily_lost",status_changes:[
            status(20,"temporarily_lost","unconfirmed"),status(30,"unconfirmed","inactive")
        ]}),
        key(2,{initial_status:"low_confidence"}),key(3,{})
    ));
    assert.equal(data.totals.trackedMs,90*minute);
    assert.equal(data.totals.lostMs,30*minute);
    assert.equal(data.totals.losses,0);
    assert.equal(availability(data.totals),2/3);
    assert.equal(availability(data.keys[2].stats),null);
    assert.equal(availability(summarize(report()).totals),null);
});

test("Активность на стыке дат и правая граница периода", () => {
    const data = summarize(report(key(1,{
        initial_status:"in_zone",initial_zone_id:"a",
        zone_changes:[zone(0,"a","b"),zone(30,"b","a"),zone(60,"a","b")],
        status_changes:[status(33,"in_zone","temporarily_lost"),status(42,"temporarily_lost","unconfirmed")]
    })));
    const days = activity(data,"days"), hours = activity(data,"hours");
    assert.equal(days.length,2);
    assert.deepEqual(days.map(d => [d.moves,d.losses]),[[1,0],[1,1]]);
    assert.equal(hours.length,24);
    assert.equal(hours[23].moves,1);
    assert.equal(hours[0].moves,1);
    assert.equal(hours[0].losses,1);
    assert.equal(hours[9].moves,0);
});

test("Постоянная комната даёт время без фиктивного входа", () => {
    const data = summarize(report(key(1,{initial_status:"in_zone",initial_zone_id:"a"})));
    assert.deepEqual(data.ranking,[{id:"a",visits:0,ms:60*minute,keys:1}]);
});

test("Выгрузки используют выбранный период и идентификатор, сводка экранирует пользовательский текст", () => {
    const data = summarize(report(key(1,{title:'=ключ;"первый"'})));
    const csv = summaryCsv(data);
    assert.ok(csv.startsWith("\ufeff"));
    assert.ok(csv.includes(`"'=ключ;""первый"""`));
    assert.ok(csv.includes(data.from) && csv.includes(data.to));
    const url = new URL(observationsUrl({from:data.from,to:data.to,key_id:1}),"http://localhost");
    assert.equal(url.pathname,"/api/reports/observations.csv");
    assert.equal(url.searchParams.get("key_id"),"1");
    assert.equal(url.searchParams.get("to"),data.to);
});
