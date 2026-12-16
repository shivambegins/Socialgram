# Socialgram performance review

## What changed

Home and profile requests now return up to 20 posts. Older and newer links use the post time and UUID together, so a new post does not shift later pages. Home records views for the returned posts only. This counts posts served, not actual time in the viewport.

The initial response contains counts and up to three names per post. Opening a comment thread or requesting more likes fetches a batch of up to 20. The feed can render while the optional news panel waits on its provider. Scroll handlers schedule one animation frame at a time and skip offscreen cards on browsers with IntersectionObserver.

The inbox reads the latest direct message and inbound unread count per person using SQL window functions. The group query fetches only the latest message per group. The posts API keeps its existing list format and computes the viewer's like status in the posts query.

## Local measurements

The baseline was commit `5a5ee0b`. Each entry counts SQL statements for one warm request through Django's test client using in-memory SQLite and Django 6.1. These figures include authentication middleware. The API row uses an anonymous request.

| Page | Before, 4 posts | After, 4 posts | Before, 40 posts | After, 40 posts |
| --- | ---: | ---: | ---: | ---: |
| Home | 39 | 13 | 147 | 13 |
| Profile | 44 | 8 | 368 | 8 |
| Inbox | 24 | 7 | 150 | 7 |
| Direct conversation | 10 | 5 | 46 | 5 |
| Notifications | 8 | 4 | 44 | 4 |
| Settings | 18 | 11 | 18 | 11 |
| Posts API | 5 | 1 | 41 | 1 |

The larger run had 40 posts by one author, one like, comment, share and notification per post, 40 other contacts, one 40-message thread with the author and 10 groups. The news cache was warm. The home response fell from about 211 KB to 112 KB before compression. The profile fell from 201 KB to 102 KB. The new pages serve the first 20 posts of 40 and defer comment text. Fetching later pages adds requests. Query counts can vary slightly for a cold cache, a new viewer or a different mix of suggestions.

## Regression checks

In a development environment with the requirements installed, use a local test database with cloud storage and external services disabled.

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test userauth.test_performance
```

The 40-post test uses Django's `CaptureQueriesContext` to enforce per-request budgets. The other tests cover pagination ties, insertions, stale links, visibility, unread counts, reaction batches, cache failures, screen time and API compatibility.

## Rollout and remaining limits

- Migration `0013_feed_indexes` adds two indexes to the posts table. Test it against a staging copy and schedule the build for a low-write period. Standard index creation can block writes on a busy table. The migration is reversible.
- The Render blueprint and runtime file use Python 3.12.16 for Django 6.1. Check for a separate Python version override on an existing service. The blueprint invokes the build script through Bash.
- SQLite counts do not establish production throughput. Check PostgreSQL query plans, lock duration, memory and p95 response times with realistic message histories before rollout.
- The posts API still returns the full list. Long message histories and the new-group member picker also need pagination or search as data grows. The inbox window query still processes the user's message history. Large conversations are the next workload to measure.
