#!/bin/bash
# Grades the repository in /app; writes /logs/verifier/reward.txt.
# Reward: 0 if any test that passed at baseline fails, otherwise the share of
# the new tests that pass. If grading cannot finish, no reward is written.
set -uo pipefail
mkdir -p /logs/verifier
exec python /tests/grade.py grade \
    --repo /app \
    --state /opt/task \
    --new-tests /tests/files \
    --fail-to-pass /tests/fail_to_pass.json \
    --pass-to-pass /tests/pass_to_pass.json \
    --test-cmd 'python -m pytest' \
    --report /tmp/task-grade/junit.xml \
    --details /logs/verifier/results.json \
    --reward /logs/verifier/reward.txt
