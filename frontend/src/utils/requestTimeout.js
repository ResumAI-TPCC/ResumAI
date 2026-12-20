export const DEFAULT_TIMEOUT = 60000; // 60 seconds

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

// Keep the deadline active until the operation (including any body read) finishes.
export async function withRequestTimeout(controller, operation, timeout = DEFAULT_TIMEOUT) {
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => {
      reject(new ApiError(
        `Request timed out after ${timeout / 1000} seconds`,
        ErrorTypes.TIMEOUT_ERROR
      ));
      controller.abort();
    }, timeout);
  });

  try {
    return await Promise.race([operation(controller.signal), deadline]);
  } finally {
    clearTimeout(timer);
  }
}
