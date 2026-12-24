#!/bin/sh
set -eu

task=$1
source_path=$2
starter="/export/$source_path"
reference="/submission/$source_path"
task_dir=${source_path%/*}
extension=${source_path##*.}

cmp "$starter" "$reference.template"
test -f "/export/$task_dir/test_public.$extension"
test ! -e "/export/$task_dir/test_private.$extension"
test -f "/opt/course/$task_dir/test_private.$extension"

grade() {
    checker grade --task "$task" "$1" /opt/course
}

expect_failed_grade() {
    if grade /work/student > /work/grade.log 2>&1; then
        cat /work/grade.log
        echo "Expected grading to fail for $task" >&2
        exit 1
    fi
    cat /work/grade.log
    grep -F "Task pipelines failed: ['$task']" /work/grade.log
}

grade /submission
mkdir /work
cp -R /export /work/student
expect_failed_grade

# This solution handles small inputs correctly but fails hidden large-number tests.
case "$extension" in
    py) sed 's/return a + b/return a + b if a < 1000 else 0/' "$reference" ;;
    cpp) sed 's/return a + b/return a < 1000 ? a + b : 0/' "$reference" ;;
    go) sed 's/return a + b/if a >= 1000 { return 0 }; return a + b/' "$reference" ;;
    rs) sed 's/^    a + b$/    if a < 1000 { a + b } else { 0 }/' "$reference" ;;
    sh) sed 's/echo \$(( \$1 + \$2 ))/echo "$(( $1 < 1000 ? $1 + $2 : 0 ))"/' "$reference" ;;
    *) echo "Unsupported language profile: $extension" >&2; exit 1 ;;
esac > "/work/student/$source_path"

if [ "$extension" = py ]; then
    # The Python private stage awards partial credit.
    grade /work/student > /work/grade.log 2>&1
    cat /work/grade.log
    grep -E "percentage=0\.[0-9]+, name='Run private tests'" /work/grade.log
else
    expect_failed_grade
fi
grep -E 'Running "[^"]*[Pp]rivate tests" stage:' /work/grade.log
