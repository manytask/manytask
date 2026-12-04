function buildGradebookCsv(table) {
    // Get current data with all calculated values
    const currentData = table.getData();


    // Get visible columns
    const visibleColumns = table.getColumns()
        .filter(col => col.isVisible())
        .map(col => col.getField());


    // Prepare data for export
    const exportData = currentData.map(row => {
        const exportRow = {};
        visibleColumns.forEach(field => {
            if (field.endsWith('_collapsed')) {

                const groupName = field.replace('_collapsed', '');
                const groupCol = table.getColumn(field);
                if (groupCol) {
                    const cell = groupCol.getCells().find(c =>
                        c.getRow().getData().username === row.username
                    );
                    if (cell) {
                        exportRow[field] = parseInt(cell.getValue()) || 0;

                    }
                }
            } else if (field.startsWith('scores.')) {
                // Handle nested scores data

                const taskName = field.split('.')[1];
                const value = row.scores && row.scores[taskName] || 0;
                exportRow[field] = value;

            } else {
                exportRow[field] = row[field];
            }
        });

        return exportRow;
    });


    // Create CSV content
    const headers = visibleColumns;
    return [
        headers.join(','),
        ...exportData.map(row =>
            headers.map(field =>
                JSON.stringify(row[field] || '')
            ).join(',')
        )
    ].join('\n');
}
