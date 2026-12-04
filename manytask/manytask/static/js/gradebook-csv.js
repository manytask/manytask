function buildGradebookCsv(table, taskGroups) {
    const fields = table.getColumns().filter(column => column.isVisible()).map(column => column.getField());

    function csvRow(values) {
        return values.map(value => '"' + String(value ?? '').replaceAll('"', '""') + '"').join(',');
    }

    function fieldValue(row, field) {
        if (field.startsWith('scores.')) {
            return row.scores?.[field.slice('scores.'.length)];
        }
        if (field.endsWith('_collapsed')) {
            const tasks = taskGroups[field.slice(0, -'_collapsed'.length)];
            return tasks.reduce((sum, task) => sum + (row.scores?.[task.name] ?? 0), 0);
        }
        return row[field];
    }

    const records = table.getData().map(row => csvRow(fields.map(field => fieldValue(row, field))));
    return [csvRow(fields), ...records].join('\r\n');
}
