# modules/interview_prep.py
# STATUS: DEFERRED — will be implemented after core agent is stable
#
# Planned functionality:
#   - Triggered when user marks a job as "interview_scheduled" in the dashboard
#   - Input: job JD + tailored resume used for application
#   - Output: prep sheet (PDF) containing:
#     - Likely interview questions (generated from JD + role type)
#     - Suggested answers using user's own experience from vault
#     - Company background summary (scraped from LinkedIn/Crunchbase)
#     - Key talking points: why this role, why this company
#   - All generated locally via Ollama
#
# To activate: remove this stub, implement InterviewPrepGenerator class,
# add route /prep/{job_id} to FastAPI dashboard


class InterviewPrepGenerator:
    """
    DEFERRED — Interview preparation module.

    Will generate interview prep sheets using:
    - Job JD analysis for likely questions
    - Candidate's vault experience for suggested answers
    - Company research for talking points

    All inference runs locally via Ollama.
    """

    def __init__(self, profile: dict, job: dict, tailored_resume: dict):
        raise NotImplementedError(
            "Interview Prep module not yet implemented. See stub.\n"
            "To implement: remove this stub, build InterviewPrepGenerator class,\n"
            "add route /prep/{job_id} to FastAPI dashboard."
        )
