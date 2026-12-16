const test = require('node:test');
const assert = require('node:assert/strict');
const {normalize, intent, ranked} = require('../gateway_mcp/help_assets/in-app-help.js');

test('common questions, concrete problems before general help', () => {
    for (const [q,topic] of [
        ['Метка проверки истекла, как подключиться?', 'expired'],
        ['Мои коллеги не видят загруженный навык', 'publish'],
        ['Как проверить подключение MCP?', 'check'],
        ['Нет доступа к каталогу','access'],
        ['Как скачать отчёт проверки?', 'report'],
        ['Как добавить навык в избранное?', 'favorites'],
        ['Где вчера открывал навык?', 'recent'],
        ['Настроить быстрый старт', 'quick'],
        ['Загрузить ZIP с навыком', 'upload'],
        ['Не получается скопировать запрос', 'copy'],
        ['Как подключить ИИ?', 'connect'],
        ['Оформить итоги встречи','meeting'],
        ['Как изменить навык?', 'version'],
        ['Что такое MCP?', 'basics'],
        ['Неизвестный термин','other']
    ]) assert.equal(intent(q).topic,topic,q);
});
test('a question never becomes a tag', () => {
    const {tags,choices} = intent('Мне нужна инструкция, как скопировать запрос и вставить его в чат КОД-999');
    assert.deepEqual(tags,['clipboard','chat']);
    assert.deepEqual(choices,['copy','use']);
    assert.equal(intent('нет доступа, скачать отчёт, метка истекла, скопировать, избранное, вход').tags.length,5);
});
const sample = {favorites:[],recent:[],items:[
    {id:'akmetron-stale-deals',title:'Зависшие сделки',prompt:'1'},
    {id:'akmetron-contract-diff',title:'Сверка версий договоров',prompt:'2'},
    {id:'meeting-protocol',title:'Протоколы',prompt:'3'}
]};
test('ranks tasks inside the returned catalogue only', () => {
    for (const [q,index] of [['Сделки давно без движения',0],['Сравнить два договора',1],['Итоги встречи',2]]) {
        assert.equal(ranked(normalize(q),sample)[0].id,sample.items[index].id);
        assert.deepEqual(ranked(normalize(q),{items:[],favorites:sample.items.map(i=>i.id),recent:[]}),[]);
    }
});
test('a specific deal task excludes weak matches', () => {
    const items = [...sample.items, {id:'loss',title:'Проигранные сделки',prompt:'4'}];
    const query = normalize('Какие сделки зависли?');
    assert.deepEqual(ranked(query,{...sample,items,favorites:['loss']}).map(i=>i.id),['akmetron-stale-deals']);
});
test('personal order breaks ties but does not insert unrelated items', () => {
    const items = ['one','two','three','four','five'].map(id=>({id,title:'Сверка условий'}));
    const state = {items,recent:['three'],favorites:['four']};
    assert.deepEqual(ranked('условий',state).map(i=>i.id),['four','three','one']);
    assert.deepEqual(ranked('встречи',state),[]);
});
