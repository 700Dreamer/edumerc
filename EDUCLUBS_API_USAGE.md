# EduClubs API Usage Guide

The EduClubs API provides access to the structured academic hierarchy (Section → Level → Subject → Topic → Subtopic → Lesson → Assessment).

**Base URL:** `/api/v1/clubs/`

## 🏫 Sections
Represents the broad education categories (e.g., Primary, Secondary).

- **List Sections:** `GET /api/v1/clubs/sections/`
- **Detail:** `GET /api/v1/clubs/sections/{id}/`

---

## 🎓 Levels
Represents class levels within a section (e.g., P.1, S.4).

- **List Levels:** `GET /api/v1/clubs/levels/`
- **Filter by Section:** `GET /api/v1/clubs/levels/?section={section_id}`
- **Ordering:** `GET /api/v1/clubs/levels/?ordering=order`

---

## 📖 Subjects
Subjects belong to specific levels.

- **List Subjects:** `GET /api/v1/clubs/subjects/`
- **Filter by Level:** `GET /api/v1/clubs/subjects/?level={level_id}`
- **Detail (Includes Topics):** `GET /api/v1/clubs/subjects/{id}/`

---

## 🧩 Topics & Subtopics
Major syllabus units and their subdivisions.

- **List Topics:** `GET /api/v1/clubs/topics/?subject={subject_id}`
- **Topic Detail (Includes Subtopics):** `GET /api/v1/clubs/topics/{id}/`
- **List Subtopics:** `GET /api/v1/clubs/subtopics/?topic={topic_id}`
- **Subtopic Detail (Includes Lessons):** `GET /api/v1/clubs/subtopics/{id}/`

---

## 📝 Lessons & Assessments
The core instructional content.

- **List Lessons:** `GET /api/v1/clubs/lessons/?subtopic={subtopic_id}` (sign-in needed; only for clubs you are a member of)
- **Lesson Detail (Includes Content & Assessments):** `GET /api/v1/clubs/lessons/{id}/`
- **Add Lesson:** `POST /api/v1/clubs/lessons/`

**Example Payload for Adding a Lesson:**
```json
{
    "title": "Introduction to Algebra",
    "subtopic": 5,
    "objectives": "- Understand variables\n- Solve simple equations",
    "content": "Full lesson text goes here...",
    "video_url": "https://example.com/video",
    "duration_minutes": 60,
    "order": 1,
    "is_published": true
}
```

- **List Assessments:** `GET /api/v1/clubs/assessments/?lesson={lesson_id}` (sign-in needed; only for clubs you are a member of)

---

## 👋 Before joining
Open to everyone. Under `/api/v1/clubs/clubs/{id}/`:

- **Preview:** `GET preview/`: lesson titles, the first published lesson in full, up to three questions, the start of the project
- **Try a question:** `POST preview/` with `{"question": id, "choice": id}`; answers `{"correct": true}`, saves nothing

To close the first lesson again, set `FREE_LESSON = False` in `educlubs/learning.py`.

---

## 📋 Finding clubs
- **Clubs of a class:** `GET /api/v1/clubs/clubs/?subcategory_id={level_id}&type=subject`
- **Search every class:** `GET /api/v1/clubs/clubs/?search=physics`
- **My clubs:** `GET /api/v1/clubs/clubs/mine/` (sign-in needed): `[{club, done, total, next}]`, last used first

## 🎯 Learning
For members of the club. The rules are in `educlubs/learning.py`. All under `/api/v1/clubs/clubs/{id}/`:

- **Progress:** `GET learning/`: topics, lessons, what is next, topics needing help
- **Mark as read:** `POST learning/` with `{"read": [lesson ids], "unread": [lesson ids]}` (lessons without a quiz)
- **Open a lesson:** `GET lessons/{lesson_id}/`. Besides `video_url` and `content` it brings `pieces` (look, try it, do it,
  read, watch, in order) and `things` (shop products the lesson uses). A lesson whose `state` is `locked` answers 403
- **Try a question inside a lesson:** `POST lessons/{lesson_id}/try/` with `{"piece": id, "choice": id}`; nothing is saved
- **Hand in a quiz:** `POST lessons/{lesson_id}/quiz/` with `{"answers": {"question id": choice_id}}`
- **Practice test:** `GET practice/?size=10` (or 20), from finished lessons only, then `POST practice/` with `{"questions": [ids], "answers": {...}}`
- **Help with a topic:** `GET topics/{topic_id}/help/`

Lessons open in order: the next one opens when the one before it is done (`LESSONS_IN_ORDER` in `educlubs/learning.py`).
Quizzes are marked on the server. Only staff see `is_correct` on choices.

---

## 💡 Pro Tips
1. **Ordering**: Use `?ordering=order` on any list endpoint to get the items in their intended syllabus sequence.
2. **Details**: The `retrieve` (detail) endpoints for **Subject**, **Topic**, **Subtopic**, and **Lesson** are nested. For example, fetching a Subject detail will return the list of its Topics.
3. **Filtering**: All lists support filtering by their immediate parent ID.
