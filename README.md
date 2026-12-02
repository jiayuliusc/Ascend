
# Ascend

> Turn career aspirations into measurable action.

Ascend is an AI-powered career planning and accountability platform that helps students discover how alumni landed their dream jobs, build personalized career roadmaps, and stay accountable for achieving their goals.

Rather than offering generic career advice, Ascend leverages real-world alumni career histories to identify potential pathways and continuously adapts its recommendations as students progress toward their career aspirations.

## Core Workflow

```mermaid
flowchart TD
    A[Dream Company and Role] --> B[Alumni Career Discovery]
    B --> C[Career Trajectory Agent]
    C --> D[Goal Planning Agent]
    D --> E[Study and Accountability Agent]
    E --> F[Track Progress]
    F --> G[Evolve Roadmap and Goals]
    G --> D
    G --> C
```

## Key Features

### 1. Career Discovery

- Identify relevant alumni based on the user's target company and role.
- Retrieve alumni career histories through LinkedIn-derived data.
- Extract and structure education, work experience, internships, and skills.
- Discover common career pathways from real-world professional experiences.

### 2. Career Trajectory Agent

- Analyze alumni career histories to identify patterns and career transitions.
- Identify recurring skills, experiences, and qualifications.
- Compare alumni trajectories with the user's current background.
- Identify skill and experience gaps.
- Generate a personalized career roadmap aligned with the user's aspirations.

### 3. Goal Planning Agent

- Translate personalized career roadmaps into actionable goals.
- Establish long-term career milestones.
- Break milestones into semester, monthly, weekly, and daily objectives.
- Prioritize tasks based on relevance, difficulty, and dependencies.
- Adapt goals based on user progress and changing priorities.

### 4. Study & Accountability Agent

- Track study sessions and task completion.
- Monitor progress toward short-term and long-term goals.
- Provide personalized accountability reminders.
- Identify areas requiring additional attention.
- Recommend adjustments based on performance and consistency.
- Feed progress data back into the planning agents to continuously refine recommendations.

### 5. Interactive Frontend

- Explore alumni career trajectories.
- Visualize personalized career roadmaps.
- Manage career milestones and daily or weekly goals.
- Start and track study sessions.
- Monitor personal progress.
- View dynamically evolving career recommendations.

## Multi-Agent Architecture

| Component | Input | Output |
| --- | --- | --- |
| Career Discovery | Target company, role, university | Structured alumni profiles |
| Career Trajectory Agent | Alumni profiles, user profile | Personalized roadmap and skill gaps |
| Goal Planning Agent | Career roadmap, user availability | Milestones and actionable goals |
| Study & Accountability Agent | Goals, study sessions, task completion | Progress insights and goal adjustments |
| Frontend | Agent outputs and user interactions | Unified user experience |

Ascend uses a modular multi-agent architecture with structured data contracts, enabling specialized agents to collaborate throughout the career planning process.

## Example User Journey

1. A student selects **Google — Machine Learning Engineer** as their career aspiration.
2. Ascend retrieves relevant alumni career histories.
3. The Career Trajectory Agent identifies common skills, experiences, and career transitions.
4. A personalized career roadmap is generated based on the student's existing qualifications.
5. The Goal Planning Agent translates the roadmap into measurable milestones and actionable tasks.
6. The student completes tasks and tracks study sessions.
7. The Study & Accountability Agent evaluates progress and identifies opportunities for improvement.
8. Ascend continuously refines the student's roadmap and goals based on their development.

## What Makes Ascend Different?

- **Evidence-Based:** Career recommendations grounded in real-world alumni experiences rather than generic advice.
- **Personalized:** Roadmaps tailored to each student's background, aspirations, and availability.
- **Actionable:** Long-term ambitions translated into manageable daily and weekly objectives.
- **Agentic:** Specialized AI agents collaborate across discovery, analysis, planning, and accountability.
- **Adaptive:** Career recommendations evolve as students acquire skills, gain experience, and complete milestones.
- **Accountability-Driven:** Bridges the gap between career planning and consistent execution.

## The Evolve Principle

Career planning should not be a static, one-time recommendation. It should be a continuous process of discovery, execution, reflection, and adaptation.

The central principle behind Ascend is **Evolve**. As students develop new skills, complete goals, gain experience, or encounter setbacks, Ascend evolves alongside them.

**Discover → Analyze → Plan → Set Goals → Study → Track Progress → Evolve**

Ascend empowers students not only to discover where they want to go, but also to understand how to get there and consistently take the steps necessary to achieve their ambitions.

## Running locally

```bash
# API (Python 3.12+, uv). It runs the LinkedIn, PathFinder, GoalPlanner and StudyCoach agents in-process.
cd backend && uv sync && uv run uvicorn server:app --reload --port 8787
# UI. Vite proxies /api to the API.
cd "Alumni Career Platform" && pnpm install && pnpm dev
```

See [backend/README.md](backend/README.md) for endpoints, optional API keys and known gaps.

## Demo walkthrough

Without API keys the app runs on offline alumni fixtures (USC only), so only these searches return alumni:

| Target role | Dream company | Result |
| --- | --- | --- |
| Software Engineer | Google | 2 alumni, full plan |
| Investment Banking Analyst | Goldman Sachs | 3 synthetic alumni |
| Software Engineer | Stripe | 1 alumni, too few to plan |

Any other search returns an empty result. A typical run: enter **Software Engineer** at **Google** on the start
screen (résumé optional) → review the parsed profile → browse alumni → pick the recommended path → confirm the
plan → start a study session and log it → check progress.
