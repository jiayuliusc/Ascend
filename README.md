
# Ascend

> Turn career aspirations into measurable action.

Ascend is an AI-powered career planning and accountability platform that helps students discover how alumni landed their dream jobs, build personalized career roadmaps, and stay accountable for achieving their goals.

Rather than offering generic career advice, Ascend uses real-world alumni career histories to identify potential pathways and continuously adapts its recommendations as students make progress.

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

## Components

### 1. Career Discovery

- Allow users to specify their dream company and role.
- Retrieve relevant alumni LinkedIn profiles and career histories through a permitted data API.
- Extract and structure relevant education, work experience, internships, and skills.
- Provide structured alumni data to the Career Trajectory Agent.

### 2. Career Trajectory Agent

- Analyze alumni career histories to identify common career pathways.
- Identify recurring skills, experiences, and qualifications.
- Compare alumni trajectories with the user's current background.
- Identify gaps between the user's current qualifications and target role.
- Generate a personalized career roadmap.

### 3. Goal Planning Agent

- Convert personalized career roadmaps into actionable goals.
- Establish long-term career milestones.
- Break milestones into semester, monthly, weekly, and daily objectives.
- Prioritize tasks based on relevance, difficulty, and dependencies.
- Update goals based on student progress.

### 4. Study & Accountability Agent

- Track study sessions and task completion.
- Monitor progress toward short-term and long-term goals.
- Provide personalized accountability reminders.
- Identify areas where the student is falling behind.
- Recommend adjustments to goals based on performance and consistency.
- Feed progress data back into the planning agents.

### 5. Frontend

Provide an interactive interface for:

- Selecting target companies and roles.
- Exploring alumni career trajectories.
- Viewing personalized career roadmaps.
- Managing milestones and daily/weekly goals.
- Starting and tracking study sessions.
- Visualizing progress and evolving recommendations.

## Example User Journey

1. A student selects **Google — Machine Learning Engineer** as their target company and role.
2. Ascend retrieves relevant alumni career histories.
3. The Career Trajectory Agent identifies common skills, internships, experiences, and career transitions.
4. The agent compares these findings with the student's background and generates a personalized roadmap.
5. The Goal Planning Agent converts the roadmap into measurable milestones and actionable tasks.
6. The student completes tasks and logs study sessions.
7. The Study & Accountability Agent evaluates the student's progress.
8. Ascend dynamically adjusts the student's goals and career roadmap based on their progress.

## Agent Architecture

| Component | Input | Output |
| --- | --- | --- |
| Career Discovery | Target company, role, university | Structured alumni profiles |
| Career Trajectory Agent | Alumni profiles, user profile | Career roadmap and skill gaps |
| Goal Planning Agent | Career roadmap, user availability | Milestones and actionable goals |
| Study & Accountability Agent | Goals, study sessions, task completion | Progress reports and adjustments |
| Frontend | Agent outputs and user interactions | Unified user experience |

## Project Scope

Ascend is a **two-week AI agent project focused on delivering a functional end-to-end demo**, not a production-ready application.

### Development Priorities

- Prioritize modular development so team members and their coding agents can work independently.
- Define shared JSON schemas and interfaces between components before integration.
- Use lightweight API routes and local JSON or mock data where appropriate.
- Avoid unnecessary infrastructure such as complex databases, authentication, and production deployment pipelines.
- Keep external API keys server-side and out of version control.
- Use LinkedIn-derived data only where access and usage are permitted.
- Use mock data when external API access is unavailable.
- Prioritize a working end-to-end workflow over feature breadth.

## Integration Contracts

Each component should communicate through agreed-upon structured inputs and outputs.

Shared data contracts should include:

- User profile
- Target company and role
- Alumni career histories
- Career roadmaps
- Skill gaps
- Career milestones
- Daily and weekly goals
- Study sessions
- Task completion
- Progress updates
- Goal revisions

These contracts allow each team member to develop, test, and iterate on their component independently without waiting for the other agents to be completed.

## Demo Success Criteria

- [ ] Select a target company and role.
- [ ] Retrieve or load relevant alumni career histories.
- [ ] Generate a personalized career roadmap.
- [ ] Identify skill and experience gaps.
- [ ] Generate long-term career milestones.
- [ ] Generate actionable weekly and daily goals.
- [ ] Record study sessions.
- [ ] Track task completion and progress.
- [ ] Dynamically adjust goals based on user progress.
- [ ] Demonstrate the complete workflow through the frontend.

## The Evolve Principle

The central theme of Ascend is **Evolve**.

Career planning should not be a static, one-time recommendation. It should be a continuous process of discovery, execution, reflection, and adaptation.

As users develop new skills, complete goals, gain experience, or encounter setbacks, Ascend evolves alongside them by continuously refining their career roadmaps and short-term objectives.

**Discover → Analyze → Plan → Set Goals → Study → Track Progress → Evolve**

Ascend bridges the gap between knowing where you want to go and consistently taking the steps to get there.
