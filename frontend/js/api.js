export function observationsUrl(params) {
    return "/api/reports/observations.csv?" + new URLSearchParams(params);
}

export async function api(path, method = "GET", data) {
    const response = await fetch("/api/" + path, {
        method, cache: "no-store", signal: AbortSignal.timeout(10000),
        headers: data ? {"Content-Type": "application/json"} : {},
        body: data ? JSON.stringify(data) : undefined
    });
    if (!response.ok) {
        const {detail} = await response.json().catch(() => ({}));
        const error = new Error(typeof detail === "string" ? detail : "Ошибка запроса (" + response.status + ")");
        error.fields = Array.isArray(detail) ? detail : [];
        error.status = response.status;
        throw error;
    }
    return response.json();
}
