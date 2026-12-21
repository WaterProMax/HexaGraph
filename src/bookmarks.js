'use strict';

const crypto = require('node:crypto');

/**
 * Bookmark business rules (interface C3).
 *
 * Responsibilities:
 *   - validate a title (non-blank) and a url (http/https only)
 *   - add a bookmark with a stable id
 *   - search bookmarks by title substring
 *   - delete a bookmark by id
 *
 * Validation failures are surfaced as a ValidationError carrying status 400,
 * so callers (the HTTP layer) can map them to a 400 response.
 */

const STATUS_BAD_REQUEST = 400;

class ValidationError extends Error {
  constructor(message, field) {
    super(message);
    this.name = 'ValidationError';
    this.status = STATUS_BAD_REQUEST;
    this.statusCode = STATUS_BAD_REQUEST;
    this.field = field;
  }
}

function isBlank(value) {
  return typeof value !== 'string' || value.trim() === '';
}

/**
 * Validate and normalize the title. Returns the trimmed title.
 * Throws ValidationError (400) when the title is missing or blank.
 */
function validateTitle(title) {
  if (isBlank(title)) {
    throw new ValidationError('title must not be blank', 'title');
  }
  return title.trim();
}

/**
 * Validate and normalize the url. Returns the trimmed url.
 * Throws ValidationError (400) unless it is an absolute http/https URL.
 */
function validateUrl(url) {
  if (isBlank(url)) {
    throw new ValidationError('url must not be blank', 'url');
  }
  const trimmed = url.trim();

  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new ValidationError('url must be a valid http or https URL', 'url');
  }

  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new ValidationError('url must be a valid http or https URL', 'url');
  }
  return trimmed;
}

/** Generate a stable, unique id for a bookmark. */
function generateId() {
  if (typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return crypto.randomBytes(16).toString('hex');
}

/**
 * Build a validated bookmark object from raw input.
 * Throws ValidationError (400) on invalid title or url.
 */
function createBookmark(input = {}) {
  const title = validateTitle(input.title);
  const url = validateUrl(input.url);
  return { id: generateId(), title, url };
}

/**
 * Add a bookmark to the given collection.
 *
 * @param {Array} bookmarks existing collection (not mutated)
 * @param {{title: string, url: string}} input raw bookmark input
 * @returns {{bookmark: object, bookmarks: Array}} the new bookmark and the
 *   new collection (existing entries followed by the new one)
 * @throws {ValidationError} with status 400 on invalid input
 */
function addBookmark(bookmarks, input = {}) {
  const list = Array.isArray(bookmarks) ? bookmarks : [];
  const bookmark = createBookmark(input);
  return { bookmark, bookmarks: [...list, bookmark] };
}

/**
 * Filter bookmarks by a title substring (case-insensitive).
 * A blank/absent keyword returns all bookmarks.
 */
function searchBookmarks(bookmarks, keyword) {
  const list = Array.isArray(bookmarks) ? bookmarks : [];
  if (isBlank(keyword)) return list.slice();
  const needle = keyword.trim().toLowerCase();
  return list.filter(
    (b) => typeof b.title === 'string' && b.title.toLowerCase().includes(needle),
  );
}

/**
 * Delete a bookmark by id.
 *
 * @returns {{removed: object|null, bookmarks: Array}} the removed bookmark
 *   (or null when not found) and the resulting collection.
 */
function deleteBookmark(bookmarks, id) {
  const list = Array.isArray(bookmarks) ? bookmarks : [];
  const index = list.findIndex((b) => b && b.id === id);
  if (index === -1) {
    return { removed: null, bookmarks: list.slice() };
  }
  const removed = list[index];
  const next = list.slice(0, index).concat(list.slice(index + 1));
  return { removed, bookmarks: next };
}

module.exports = {
  ValidationError,
  STATUS_BAD_REQUEST,
  validateTitle,
  validateUrl,
  generateId,
  createBookmark,
  addBookmark,
  searchBookmarks,
  deleteBookmark,
};
