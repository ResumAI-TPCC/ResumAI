/**
 * API Utility Functions - Connect to Backend Server
 * 
 * RA-22: Upload Logic with progress tracking
 * Based on Design Doc: 4.2.1 Upload & Parse Resume
 * 
 * Enhanced with:
 * - Timeout control (60 seconds)
 * - AbortController support for cancellation
 * - Better error classification
 *
 * LLM endpoints return their result in the original HTTP request. A legacy
 * 202 response is supported during rollout, but a 200 response never polls.
 */

import { ENV } from '../config/env.js'

const API_BASE_URL = ENV.API_BASE_URL;
const DEFAULT_TIMEOUT = 60000; // 60 seconds

// Includes cold start, server processing, and reading the response body.
const LLM_TIMEOUT_MS = 270000;
const POLL_INTERVAL_MS = 2000;

/**
 * Custom error class for API errors with classification
 */
export class ApiError extends Error {
  constructor(message, type = 'UNKNOWN_ERROR', originalError = null) {
    super(message);
    this.name = 'ApiError';
    this.type = type;
    this.originalError = originalError;
  }
}

/**
 * Error types for classification
 */
export const ErrorTypes = {
  NETWORK_ERROR: 'NETWORK_ERROR',
  TIMEOUT_ERROR: 'TIMEOUT_ERROR',
  SERVER_ERROR: 'SERVER_ERROR',
  CLIENT_ERROR: 'CLIENT_ERROR',
  CANCELLED: 'CANCELLED',
  VALIDATION_ERROR: 'VALIDATION_ERROR',
  UNKNOWN_ERROR: 'UNKNOWN_ERROR',
};

/**
 * Keep one deadline active through fetch, JSON parsing, and legacy polling.
 * Cancellation also rejects if a transport has not yet reacted to abort().
 */
async function withLlmDeadline(operation, externalController) {
  const controller = new AbortController();
  const externalSignal = externalController?.signal;
  if (externalSignal?.aborted) {
    throw new ApiError('Request cancelled', ErrorTypes.CANCELLED);
  }

  let timedOut = false;
  const abortError = () => new ApiError(
    timedOut ? 'Request timed out after 270 seconds. Please try again.' : 'Request cancelled',
    timedOut ? ErrorTypes.TIMEOUT_ERROR : ErrorTypes.CANCELLED
  );
  const abortRequest = () => controller.abort();
  let onAbort;
  const aborted = new Promise((_, reject) => {
    onAbort = () => reject(abortError());
    controller.signal.addEventListener('abort', onAbort, { once: true });
  });
  externalSignal?.addEventListener('abort', abortRequest, { once: true });
  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, LLM_TIMEOUT_MS);

  try {
    return await Promise.race([operation(controller.signal), aborted]);
  } catch (error) {
    if (controller.signal.aborted) throw abortError();
    if (error instanceof ApiError) throw error;
    if (error?.name === 'AbortError') {
      throw new ApiError('Request cancelled', ErrorTypes.CANCELLED, error);
    }
    throw new ApiError('Unable to reach the server. Please try again.', ErrorTypes.NETWORK_ERROR, error);
  } finally {
    clearTimeout(timeoutId);
    controller.signal.removeEventListener('abort', onAbort);
    externalSignal?.removeEventListener('abort', abortRequest);
  }
}

const isRecord = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);

function invalidResponse() {
  return new ApiError('Invalid response format from server', ErrorTypes.SERVER_ERROR);
}

async function readJsonResponse(response) {
  try {
    return await response.json();
  } catch (error) {
    if (error?.name === 'AbortError') throw error;
    throw invalidResponse();
  }
}

/**
 * Handle HTTP response and extract error information
 * @param {Response} response - Fetch response object
 * @returns {Promise<void>} - Throws error if response is not ok
 */
async function handleErrorResponse(response) {
  let errorData;
  try {
    errorData = await response.json();
  } catch (error) {
    if (error?.name === 'AbortError') throw error;
  }

  const validationDetails = Array.isArray(errorData?.detail)
    ? errorData.detail.map((item) => item?.msg || item?.message).filter(Boolean).join(' ')
    : '';
  const fallback = response.status === 429
    ? 'Server is busy. Please try again in a moment.'
    : `Request failed with status ${response.status}`;
  const errorMessage = (typeof errorData?.detail === 'string' && errorData.detail)
    || (typeof errorData?.message === 'string' && errorData.message)
    || validationDetails
    || fallback;
  const type = response.status === 504 ? ErrorTypes.TIMEOUT_ERROR
    : response.status === 429 || response.status >= 500 ? ErrorTypes.SERVER_ERROR
      : ErrorTypes.CLIENT_ERROR;
  throw new ApiError(errorMessage, type);
}

/**
 * @param {number} ms
 * @param {AbortSignal} [signal]
 * @returns {Promise<void>}
 */
function sleep(ms, signal = null) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new ApiError('Request cancelled', ErrorTypes.CANCELLED));
      return;
    }

    const onAbort = () => {
      clearTimeout(timeoutId);
      reject(new ApiError('Request cancelled', ErrorTypes.CANCELLED));
    };
    const timeoutId = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

/**
 * Temporary compatibility for an older backend during a staged deployment.
 * The caller's single request deadline also covers these GETs and their bodies.
 */
async function pollLegacyJobResult(jobId, signal) {
  while (true) {
    if (signal.aborted) {
      throw new ApiError('Request cancelled', ErrorTypes.CANCELLED);
    }
    const response = await fetch(`${API_BASE_URL}/jobs/${encodeURIComponent(jobId)}`, { signal });
    if (!response.ok) await handleErrorResponse(response);
    const body = await readJsonResponse(response);
    if (body?.code !== 200 || body?.status !== 'ok' || !isRecord(body?.data)) {
      throw invalidResponse();
    }
    const { status, result, error } = body.data;
    if (status === 'completed') {
      if (!isRecord(result)) throw invalidResponse();
      return result;
    }
    if (status === 'failed') {
      throw new ApiError(error || 'Job processing failed. Please try again.', ErrorTypes.SERVER_ERROR);
    }
    if (status !== 'pending' && status !== 'processing') throw invalidResponse();
    await sleep(POLL_INTERVAL_MS, signal);
  }
}

/**
 * Submit one LLM operation and return its business data. Never retry a POST:
 * a lost response does not prove that the server did not process the request.
 */
export async function requestLlmResult(path, payload, controller = null) {
  return withLlmDeadline(async (signal) => {
    const response = await fetch(`${API_BASE_URL}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    });
    if (!response.ok) await handleErrorResponse(response);
    const body = await readJsonResponse(response);
    if (body?.code !== response.status || body?.status !== 'ok' || !isRecord(body?.data)) {
      throw invalidResponse();
    }
    if (response.status === 200) return body.data;
    if (response.status === 202 && typeof body.data.job_id === 'string' && body.data.job_id.trim()) {
      return pollLegacyJobResult(body.data.job_id, signal);
    }
    throw invalidResponse();
  }, controller);
}

/**
 * Upload resume file to backend with progress tracking
 * 
 * Endpoint: POST /api/resumes
 * Request: multipart/form-data with 'file' field
 * Response: { status, data: { sid, timestamp, expireAt } }
 * 
 * @param {File} file - The resume file to upload (PDF, DOCX, max 10MB)
 * @param {function} onProgress - Optional progress callback (0-100)
 * @param {AbortController} externalController - Optional external AbortController
 * @returns {Promise<Object>} - Response with sid and metadata
 */
export async function uploadResume(file, onProgress = null, externalController = null) {
  const formData = new FormData();
  formData.append('file', file);

  // Use external controller if provided
  // Note: XMLHttpRequest doesn't use AbortController directly
  // We handle abort through event listeners instead

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let timedOut = false;

    const timeoutId = setTimeout(() => {
      timedOut = true;
      xhr.abort();
    }, DEFAULT_TIMEOUT);

    // Track upload progress
    if (onProgress) {
      xhr.upload.addEventListener('progress', (event) => {
        if (event.lengthComputable) {
          const percentComplete = Math.round((event.loaded / event.total) * 100);
          onProgress(percentComplete);
        }
      });
    }

    // Handle completion
    xhr.addEventListener('load', () => {
      clearTimeout(timeoutId);
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          const response = JSON.parse(xhr.responseText);
          resolve(response);
        } catch {
          reject(new ApiError('Invalid response format', ErrorTypes.SERVER_ERROR));
        }
      } else {
        try {
          const errorData = JSON.parse(xhr.responseText);
          reject(new ApiError(
            errorData.detail || `Upload failed: ${xhr.status}`,
            xhr.status >= 500 ? ErrorTypes.SERVER_ERROR : ErrorTypes.CLIENT_ERROR
          ));
        } catch {
          reject(new ApiError(
            `Upload failed: ${xhr.status}`,
            ErrorTypes.SERVER_ERROR
          ));
        }
      }
    });

    // Handle errors
    xhr.addEventListener('error', () => {
      clearTimeout(timeoutId);
      reject(new ApiError('Network error occurred', ErrorTypes.NETWORK_ERROR));
    });

    xhr.addEventListener('abort', () => {
      clearTimeout(timeoutId);
      if (timedOut) {
        reject(new ApiError(
          `Upload timed out after ${DEFAULT_TIMEOUT / 1000} seconds`,
          ErrorTypes.TIMEOUT_ERROR
        ));
      } else {
        reject(new ApiError('Upload cancelled', ErrorTypes.CANCELLED));
      }
    });

    // Listen to external abort signal
    if (externalController) {
      externalController.signal.addEventListener('abort', () => {
        xhr.abort();
      });
    }

    // Send request to /api/resumes/ (trailing slash required by FastAPI router)
    xhr.open('POST', `${API_BASE_URL}/resumes/`);
    xhr.send(formData);
  });
}

/**
 * Analyze resume quality
 * @param {string} sessionId - Session ID
 * @param {AbortController} controller - Optional AbortController for cancellation
 * @returns {Promise<Object>} Analysis suggestions
 * @throws {ApiError} If sessionId is empty or API call fails
 */
export async function analyzeResume(sessionId, controller = null) {
  // Validate input
  if (!sessionId || typeof sessionId !== 'string' || sessionId.trim() === '') {
    throw new ApiError('Session ID is required and cannot be empty', ErrorTypes.VALIDATION_ERROR);
  }

  const data = await requestLlmResult('/resumes/analyze', { session_id: sessionId.trim() }, controller);
  if (!Array.isArray(data.suggestions)) throw invalidResponse();
  return { status: 'ok', data };
}

/**
 * Match resume with job description
 * @param {string} sessionId - Session ID
 * @param {string} jobDescription - Job description text
 * @param {string} jobTitle - Job title (optional)
 * @param {string} companyName - Company name (optional)
 * @param {AbortController} controller - Optional AbortController for cancellation
 * @returns {Promise<Object>} Match score and suggestions
 */
export async function matchResumeWithJob(sessionId, jobDescription, jobTitle = '', companyName = '', controller = null) {
  const data = await requestLlmResult('/resumes/match', {
    session_id: sessionId,
    job_description: jobDescription,
    job_title: jobTitle,
    company_name: companyName,
  }, controller);
  if (!Number.isFinite(data.match_score) || !Array.isArray(data.suggestions)) throw invalidResponse();
  return { status: 'ok', data };
}

/**
 * Optimize resume and generate file
 * @param {string} sessionId - Session ID
 * @param {string} jobDescription - Job description (optional)
 * @param {string} template - Template name (optional)
 * @param {AbortController} controller - Optional AbortController for cancellation
 * @returns {Promise<Object>} Encoded file data
 */
export async function optimizeResume(sessionId, jobDescription = '', template = 'modern', controller = null) {
  const data = await requestLlmResult('/resumes/optimize', {
    session_id: sessionId,
    job_description: jobDescription,
    template,
  }, controller);
  if (typeof data.encoded_file !== 'string' || !data.encoded_file) throw invalidResponse();
  return { status: 'ok', data };
}
