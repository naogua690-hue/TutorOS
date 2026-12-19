import type {
  CorpusFilters,
  FSRSReviewRequest,
  FSRSReviewResponse,
  CorpusItem,
  CorpusPage,
  CorpusPatch,
  EvaluateRequest,
  EvaluationResult,
  Submission,
  SubmissionAccepted,
  SubmissionEvent,
} from "./writing-types";

export class WritingHttpError extends Error {
  constructor(public readonly status: number, public readonly detail: unknown) {
    super(typeof detail === "string" ? detail : `Writing API returned HTTP ${status}`);
    this.name = "WritingHttpError";
  }
}

interface ClientOptions {
  fetch?: typeof fetch;
  headers?: HeadersInit;
  credentials?: RequestCredentials;
}

interface StreamOptions {
  signal?: AbortSignal;
  lastEventId?: string;
}

export interface StreamEvent extends SubmissionEvent {
  eventId: string;
}

export class WritingClient {
  private readonly apiUrl: string;
  private readonly http: typeof fetch;

  constructor(baseUrl = "", private readonly options: ClientOptions = {}) {
    this.apiUrl = baseUrl.replace(/\/+$/, "") + "/api/v1";
    this.http = options.fetch ?? globalThis.fetch.bind(globalThis);
  }

  submit(body: EvaluateRequest, sync: true, signal?: AbortSignal): Promise<EvaluationResult>;
  submit(body: EvaluateRequest, sync?: false, signal?: AbortSignal): Promise<SubmissionAccepted>;
  submit(body: EvaluateRequest, sync: boolean, signal?: AbortSignal): Promise<EvaluationResult | SubmissionAccepted>;
  submit(
    body: EvaluateRequest, sync = false, signal?: AbortSignal,
  ): Promise<EvaluationResult | SubmissionAccepted> {
    return this.json(`/writing/evaluate${sync ? "?sync=true" : ""}`, {
      method: "POST", body: JSON.stringify(body), signal: signal ?? null,
    });
  }

  getSubmission(id: string, signal?: AbortSignal): Promise<Submission> {
    return this.json(`/writing/submissions/${encodeURIComponent(id)}`, { signal: signal ?? null });
  }

  listCorpus(filters: CorpusFilters = {}, signal?: AbortSignal): Promise<CorpusPage> {
    return this.corpusPage("/corpus", filters, signal);
  }

  getDueCorpus(filters: Pick<CorpusFilters, "track" | "limit" | "offset"> = {}, signal?: AbortSignal): Promise<CorpusPage> {
    return this.corpusPage("/corpus/due", filters, signal);
  }

  reviewCorpus(id: number, review: FSRSReviewRequest, signal?: AbortSignal): Promise<FSRSReviewResponse> {
    return this.json(`/corpus/${id}/review`, {
      method: "POST", body: JSON.stringify(review), signal: signal ?? null,
    });
  }

  private corpusPage(path: string, filters: CorpusFilters, signal?: AbortSignal): Promise<CorpusPage> {
    const query = new URLSearchParams();
    for (const [name, value] of Object.entries(filters)) {
      if (value !== undefined) query.set(name, String(value));
    }
    const suffix = query.size ? `?${query}` : "";
    return this.json(`${path}${suffix}`, { signal: signal ?? null });
  }

  updateCorpus(id: number, patch: CorpusPatch, signal?: AbortSignal): Promise<CorpusItem> {
    return this.json(`/corpus/${id}`, { method: "PATCH", body: JSON.stringify(patch), signal: signal ?? null });
  }

  async *streamSubmission(id: string, options: StreamOptions = {}): AsyncGenerator<StreamEvent> {
    const headers = new Headers({ Accept: "text/event-stream" });
    if (options.lastEventId !== undefined) headers.set("Last-Event-ID", options.lastEventId);
    const response = await this.request(`/writing/submissions/${encodeURIComponent(id)}/stream`, {
      headers, signal: options.signal ?? null,
    });
    if (!response.body) throw new Error("SSE response has no body");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let eventId = options.lastEventId ?? "";
    let data: string[] = [];

    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          const field = line.endsWith("\r") ? line.slice(0, -1) : line;
          if (field.startsWith("id:")) eventId = field.slice(3).trim();
          if (field.startsWith("data:")) data.push(field.slice(5).replace(/^ /, ""));
          if (field === "" && data.length > 0) {
            const event: SubmissionEvent = JSON.parse(data.join("\n"));
            data = [];
            yield { ...event, eventId };
            if (event.status === "done" || event.status === "failed") return;
          }
        }
      }
      if (eventId !== "4") throw new Error("Writing event stream ended before a terminal state");
    } finally {
      try {
        await reader.cancel();
      } catch {
        // An aborted fetch has already closed the stream.
      } finally {
        reader.releaseLock();
      }
    }
  }

  private async json<T>(path: string, init: RequestInit): Promise<T> {
    const response = await this.request(path, init);
    return response.json() as Promise<T>;
  }

  private async request(path: string, init: RequestInit): Promise<Response> {
    const headers = new Headers(this.options.headers);
    new Headers(init.headers).forEach((value, name) => headers.set(name, value));
    if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await this.http(this.apiUrl + path, {
      credentials: this.options.credentials ?? "same-origin", ...init, headers,
    });
    if (!response.ok) {
      const body = await response.text();
      let detail: unknown = body;
      try {
        const parsed = JSON.parse(body);
        detail = parsed?.detail ?? parsed;
      } catch {
        // Preserve a plain-text response from a host or reverse proxy.
      }
      throw new WritingHttpError(response.status, detail);
    }
    return response;
  }
}
