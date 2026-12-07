"""Private grading configuration for ONE activity.

Copy this file next to the corresponding answer_key.csv. Edit only this file
when preparing another activity. Never distribute it to students.
No imports from evaluate_submissions.py or grader.py are needed.
"""

# Global defaults (can be overridden for individual questions).
DEFAULT_POINTS = 1.0
DEFAULT_RTOL = 1e-5
DEFAULT_ATOL = 1e-8
DEFAULT_CODE_TEST_SCORING = "all"  # "all" or "proportional"
DEFAULT_MANUAL_TYPES = {"manual_text"}

# Only enter questions that need different settings from the defaults.
# IDs must match those in answer_key.csv. Examples below are commented out
# so that this template does not assign arbitrary weights to your activity.
QUESTION_CONFIG = {
    # Numerical question:
    # "q1": {"points": 2, "rtol": 1e-4, "atol": 1e-8},

    # Several subquestions: equal credit per correct top-level component.
    # "q3": {"points": 3, "partial_credit": True},

    # Manual review (manual_text is already manual by default).
    # "q5": {"points": 2, "mode": "manual"},

    # Graphical exercise: amplitude tolerance.
    # "q25": {"points": 1, "rtol": 0, "atol": 0.1},

    # Code question: configure tests for every automatically graded code item.
    # "q26": {
    #     "points": 3,
    #     "mode": "code",
    #     "timeout": 3,
    #     "test_scoring": "proportional",  # or "all"
    #     "tests": [
    #         {"name": "DC gain", "code": "assert np.isclose(H(0), 1.0)"},
    #         {"name": "Value at t=1", "code": "assert np.isclose(H(1), 0.5)"},
    #         "assert np.isclose(H(2), 1/3)",
    #     ],
    # },
}
