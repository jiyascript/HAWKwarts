export const TRANSCRIPT_ACCEPT =
  ".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg"
export const TRANSCRIPT_MAX_BYTES = 10 * 1024 * 1024

const SUPPORTED_TYPES = ["application/pdf", "image/png", "image/jpeg"]
const SUPPORTED_EXTENSION = /\.(pdf|png|jpe?g)$/i
// Keeps the progress state readable even when a small file is read instantly.
const MIN_FEEDBACK_MS = 650

export class UploadCancelled extends Error {
  constructor() {
    super("Upload cancelled")
  }
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function validateTranscriptFile(file: File): string | null {
  if (
    !SUPPORTED_TYPES.includes(file.type) &&
    !SUPPORTED_EXTENSION.test(file.name)
  ) {
    return "That file type isn’t supported. Please choose a PDF, PNG, or JPG."
  }
  if (file.size === 0) return "That file is empty. Please choose another one."
  if (file.size > TRANSCRIPT_MAX_BYTES) {
    return `That file is ${formatBytes(file.size)}. Please choose one under 10 MB.`
  }
  return null
}

function hasSupportedSignature(bytes: Uint8Array): boolean {
  const isPdf =
    bytes[0] === 0x25 &&
    bytes[1] === 0x50 &&
    bytes[2] === 0x44 &&
    bytes[3] === 0x46
  const isPng =
    bytes[0] === 0x89 &&
    bytes[1] === 0x50 &&
    bytes[2] === 0x4e &&
    bytes[3] === 0x47
  const isJpeg = bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff
  return isPdf || isPng || isJpeg
}

// mirrors TranscriptResult from website/src/custom/api.ts (workspace's "Import Transcript" button)
export interface OnboardingTranscriptResult {
  semesters: {
    id: string
    label: string
    courses: { code: string; name: string; credits: number }[]
  }[]
  counts: { completed: number; transfer: number; in_progress: number }
  warnings: string[]
  validation_errors: string[]
  agent_loaded: boolean
}

export interface TranscriptUpload {
  promise: Promise<OnboardingTranscriptResult> 
  cancel: () => void
}

/**
 * Uploads the transcript to the backend parser (POST /transcript), which extracts
 * the student's academic history and loads it for the advising agent and scheduler.
 */
export function uploadTranscript(
  file: File,
  onProgress: (fraction: number) => void,
): TranscriptUpload {
  const xhr = new XMLHttpRequest()
  let cancelled = false

  const promise = new Promise<OnboardingTranscriptResult>((resolve, reject) => {
    const form = new FormData()
    form.append("file", file)

    xhr.open("POST", "http://localhost:8000/transcript")

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        onProgress(Math.min(0.95, event.loaded / event.total))
      }
    }

    xhr.onload = () => {
      if (cancelled) return  // onabort already rejected
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          const data = JSON.parse(xhr.responseText) as OnboardingTranscriptResult
          onProgress(1)
          resolve(data)
        } catch {
          reject(new Error("The server's response couldn't be read. Please try again."))
        }
      } else {
        let message = "That file could not be processed. Please try again."
        try {
          const data = JSON.parse(xhr.responseText)
          if (data?.detail) message = data.detail
        } catch {
          // keep the generic message
        }
        reject(new Error(message))
      }
    }

    xhr.onerror = () =>
      reject(new Error("We couldn't reach the server. Please check your connection and try again."))

    xhr.onabort = () => reject(new UploadCancelled())

    xhr.send(form)
  })

  return {
    promise,
    cancel: () => {
      cancelled = true
      xhr.abort()
    },
  }
}
