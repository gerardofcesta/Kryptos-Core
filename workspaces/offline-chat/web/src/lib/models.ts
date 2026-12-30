/** Parts of the names of models that only search documents: the same list as `config.py` (a test compares them). */
const SEARCH_ONLY = ["embed", "bge-", "e5-", "gte-", "minilm"];

/** False for the models that turn text into numbers for the search: they cannot answer a question. */
export const canAnswer = (name: string): boolean => !SEARCH_ONLY.some((part) => name.toLowerCase().includes(part));
