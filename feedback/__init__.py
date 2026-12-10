"""Formative feedback agent for the unlu-sd2026 autograder.

Runs after the hidden tests, only for failing submissions. It never decides
the grade: the score is whatever pytest says. See docs/feedback-agent.md.
"""
