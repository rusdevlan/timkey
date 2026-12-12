import test from "node:test";
import assert from "node:assert/strict";
import {alertChanges,elapsed,outageCause,problems,warningText} from "../js/equipment.js";

const board = {scanner_id:"s1",title:"Кабинет 201",status:"online",telemetry:{stale:false},alerts:[]};
const offline = {...board,status:"offline",telemetry:{stale:true},alerts:["offline"]};
const weak = {...board,alerts:["weak_wifi"]};

test("Длительности различают пустую диагностику, ноль и несколько суток", () => {
    assert.equal(elapsed(null),"—");
    assert.equal(elapsed(undefined),"—");
    assert.equal(elapsed(0),"0 с");
    assert.equal(elapsed(3599),"59 мин 59 с");
    assert.equal(elapsed(86400),"1 д");
    assert.equal(elapsed(2*86400+3661),"2 д 1 ч 1 мин 1 с");
});

test("У неактивной платы прошлый уровень Wi-Fi не вызывает предупреждение", () => {
    assert.deepEqual(problems({...weak,status:"offline"}),["offline"]);
    assert.deepEqual(problems({status:"online"}),[]);
    assert.equal(warningText({...board,alerts:["telemetry_stale"]}),"Данные диагностики устарели");
    assert.equal(warningText({...board,alerts:["weak_wifi","ble_stopped"]}),
        "Слабый сигнал Wi-Fi · Сканирование BLE остановлено");
});

test("При открытии и повторных опросах уведомления не дублируются", () => {
    assert.deepEqual(alertChanges([], [weak,offline]),[]);
    assert.deepEqual(alertChanges([weak],[weak]),[]);
    assert.deepEqual(alertChanges([{...board,status:"unknown"}],[board]),[]);
    assert.deepEqual(alertChanges([{...weak,alerts:["weak_wifi","ble_stopped"]}],
        [{...weak,alerts:["ble_stopped","weak_wifi"]}]),[]);
    assert.deepEqual(alertChanges([board],[weak]),[{id:"s1",title:board.title,text:"Слабый сигнал Wi-Fi"}]);
});

test("Отключение и восстановление относятся к идентификатору, даже если изменился порядок", () => {
    const second = {...board,scanner_id:"s2"};
    assert.deepEqual(alertChanges([board,second],[second,offline]),
        [{id:"s1",title:board.title,text:"Нет связи с платой"}]);
    assert.equal(alertChanges([offline],[board])[0].text,"Показатели в норме");
    assert.equal(alertChanges([offline],[{...board,telemetry:null}])[0].text,"Связь восстановлена");
    assert.equal(outageCause("timeout"),"Тайм-аут связи");
    assert.equal(outageCause("status_topic"),"Сообщение MQTT");
    assert.equal(outageCause(null),"—");
});
