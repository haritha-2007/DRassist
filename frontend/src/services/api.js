import axios from "axios";

const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || "",
});

api.interceptors.request.use((config) => {
  const auth = getAuth();
  if (auth?.token) config.headers.Authorization = `Bearer ${auth.token}`;
  return config;
});

export function setAuth(user) {
  if (user) localStorage.setItem("drassist_user", JSON.stringify(user));
  else localStorage.removeItem("drassist_user");
}

export function getAuth() {
  try {
    const auth = JSON.parse(localStorage.getItem("drassist_user") || "null");
    return auth?.token ? auth : null;
  } catch {
    return null;
  }
}

export const login = (healthcare_worker_id, password) =>
  api.post("/api/auth/login", { healthcare_worker_id, password }).then((r) => r.data);

export const register = (payload) =>
  api.post("/api/auth/register", payload).then((r) => r.data);

export const listStates = () => api.get("/api/locations/states").then((r) => r.data);
export const listDistricts = (stateId) =>
  api.get(`/api/locations/districts/${stateId}`).then((r) => r.data);
export const listTaluks = (districtId) =>
  api.get(`/api/locations/taluks/${districtId}`).then((r) => r.data);

export const health = () => api.get("/api/health").then((r) => r.data);
export const stats = () => api.get("/api/stats").then((r) => r.data);
export const listPatients = () => api.get("/api/patients").then((r) => r.data);
export const getPatient = (id) => api.get(`/api/patients/${id}`).then((r) => r.data);
export const createPatient = (payload) => api.post("/api/patients", payload).then((r) => r.data);
export const patientHistory = (id) => api.get(`/api/patients/${id}/history`).then((r) => r.data);
export const listScreenings = () => api.get("/api/screenings").then((r) => r.data);
export const getScreening = (id) => api.get(`/api/screenings/${id}`).then((r) => r.data);
export const reviewQueue = () => api.get("/api/reviews/queue").then((r) => r.data);

export async function uploadScreening(patientId, file) {
  const form = new FormData();
  form.append("patient_id", patientId);
  form.append("file", file);
  const { data } = await api.post("/api/screenings/upload", form);
  return data;
}

export const analyzeScreening = (id) =>
  api.post(`/api/screenings/${id}/analyze`).then((r) => r.data);

export const submitReview = (id, payload) =>
  api.post(`/api/screenings/${id}/doctor-review`, payload).then((r) => r.data);

export async function previewBulkPdf(file) {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post("/api/bulk/preview", form);
  return data;
}

export const getBulkBatch = (batchId) =>
  api.get(`/api/bulk/${batchId}`).then((r) => r.data);

export const confirmBulkBatch = (batchId) =>
  api.post(`/api/bulk/${batchId}/confirm`).then((r) => r.data);

export function bulkPreviewImageUrl(batchId, pageNumber) {
  const auth = getAuth();
  const token = auth?.token ? `?token=${encodeURIComponent(auth.token)}` : "";
  return `/api/bulk/${batchId}/preview-image/${pageNumber}${token}`;
}

export function authenticatedReportUrl(reportUrl) {
  const auth = getAuth();
  const token = auth?.token ? `?token=${encodeURIComponent(auth.token)}` : "";
  if (!reportUrl) return reportUrl;
  return `${reportUrl}${reportUrl.includes("?") ? "&" : "?"}token=${encodeURIComponent(auth?.token || "")}`;
}

const authQuery = () => {
  const auth = getAuth();
  return auth?.token ? `?token=${encodeURIComponent(auth.token)}` : "";
};

export const reportUrl = (id) => `/api/screenings/${id}/report${authQuery()}`;
export const imageUrl = (id) => `/api/screenings/${id}/image${authQuery()}`;
export const gradcamUrl = (id) => `/api/screenings/${id}/gradcam${authQuery()}`;

export default api;
