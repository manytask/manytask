const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const source = readFileSync(path.join(__dirname, '../../manytask/static/js/gradebook-csv.js'), 'utf8');
const buildGradebookCsv = vm.runInNewContext(source + '\nbuildGradebookCsv;');

function table(fields, rows, hidden = []) {
    return {
        getColumns: () => fields.map(field => ({
            isVisible: () => !hidden.includes(field),
            getField: () => field,
        })),
        getData: () => rows,
    };
}

test('exports a recorded zero separately from missing scores and grades', () => {
    const data = table(['username', 'scores.lab.1', 'grade', 'total_score'], [
        {username: 'ada', scores: {'lab.1': 0}, grade: null, total_score: 0},
        {username: 'lin', scores: {}, grade: 0, total_score: 8},
    ]);
    assert.equal(buildGradebookCsv(data, {}), [
        '"username","scores.lab.1","grade","total_score"',
        '"ada","0","","0"',
        '"lin","","0","8"',
    ].join('\r\n'));
});

test('quotes headers and preserves commas, quotes and line breaks in text', () => {
    const data = table(['scores.a,"b"', 'comment'], [
        {scores: {'a,"b"': -3}, comment: 'Сдано, "верно"\r\nстрока 2\nстрока 3'},
    ]);
    assert.equal(buildGradebookCsv(data, {}),
        '"scores.a,""b""","comment"\r\n"-3","Сдано, ""верно""\r\nстрока 2\nстрока 3"');
});

test('exports visible columns in order and calculates collapsed totals for every row', () => {
    const data = table(['week_collapsed', 'scores.lab', 'username'], [
        {username: 'ada', scores: {lab: 3, project: 4}},
        {username: 'lin', scores: {lab: 0}},
    ], ['scores.lab']);
    const groups = {week: [{name: 'lab'}, {name: 'project'}]};
    assert.equal(buildGradebookCsv(data, groups), '"week_collapsed","username"\r\n"7","ada"\r\n"0","lin"');
});
