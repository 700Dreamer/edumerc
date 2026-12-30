# Search

`GET /api/v1/search/?q=help with fractions` (no sign-in needed, 120 searches a minute each)

```json
{"query": "maths p7", "results": [
  {"kind": "product", "id": 96, "module": "edushop", "title": "Mathematics Pupil Book P7",
   "detail": "UGX 27,000", "link": "/edushop/product/mathematics-pupil-book-p7"}
]}
```

Results come best first, up to 60. `kind` is school, club, product, material, coach, scholarship or campaign.

## How it works
- `search/sources.py`: what can be found and what is said about it. Add a module here. Only put in what every customer may see.
- `search/glossary.py`: Swahili and Luganda school words with their English. Add words freely.
- `search/index.py`: keeps the index in step. Saving a record updates its words at once; the background worker reads its meaning within 5 minutes, and rebuilds everything each night.
- `search/meaning.py`: the language model. It runs on our own server and downloads itself once (about 125 MB).
- `search/finder.py`: puts matches by word and by meaning together.

## Going live
1. `pip install -r requirements.txt`
2. `python manage.py migrate`
3. `python manage.py rebuild_search` once, to fill the index. It says so if the database has no pgvector.
4. Start the worker as usual (`ensure_schedules` adds the two new jobs).

Without pgvector, the model or the worker, search still works by matching words.
Set `SEARCH_BY_MEANING=False` to save memory (about 350 MB in each web process and in the worker).
Set `SEARCH_MODEL_DIR` to a folder that survives deploys to avoid downloading the model again.
