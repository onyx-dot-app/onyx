/** The stopwords of `ENGLISH_STOPWORDS` in
 * `backend/onyx/natural_language_processing/english_stopwords.py` that a
 * search word can be: a word holds no apostrophe. */
const STOPWORDS = new Set(
  `
  a about above after again against ain all am an and any are aren as at
  be because been before being below between both but by can couldn d did
  didn do does doesn doing don down during each few for from further had
  hadn has hasn have haven having he her here hers herself him himself his
  how i if in into is isn it its itself just ll m ma me mightn more most
  mustn my myself needn no nor not now o of off on once only or other our
  ours ourselves out over own re s same shan she should shouldn so some
  such t than that the their theirs them themselves then there these they
  this those through to too under until up ve very was wasn we were weren
  what when where which while who whom why will with won wouldn y you your
  yours yourself yourselves
`
    .trim()
    .split(/\s+/)
);

// Python's `[^\W_]+`, as `_SEARCH_WORD` in `backend/onyx/db/chat_artifact_sql.py`.
const SEARCH_WORD =
  /(?:(?!_)[\p{Alphabetic}\p{M}\p{Nd}\p{Pc}\p{Join_Control}])+/gu;

/** `word` without the marks at its ends, as `strip_stopwords` looks it up. */
function stopwordCore(word: string): string {
  return word.replace(/^[^\p{L}\p{N}_']+|[^\p{L}\p{N}_']+$/gu, "");
}

/**
 * The terms that a Library name search matches, as the server's
 * `search_terms` (`backend/onyx/db/chat_artifact_sql.py`), in lower case: the
 * words of `query` without stopwords, or all its words when each is a
 * stopword. A query with no word is one term; a blank query has none.
 */
export function librarySearchTerms(query: string): string[] {
  const words = query.toLowerCase().match(SEARCH_WORD) ?? [];
  if (words.length === 0) {
    const stripped = query.trim().toLowerCase();
    return stripped ? [stripped] : [];
  }
  const terms = words.filter((word) => !STOPWORDS.has(stopwordCore(word)));
  return terms.length > 0 ? terms : words;
}
