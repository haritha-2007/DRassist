import React, { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  analyzeScreening,
  bulkPreviewImageUrl,
  authenticatedReportUrl,
  confirmBulkBatch,
  createPatient,
  getBulkBatch,
  listPatients,
  previewBulkPdf,
  uploadScreening,
} from "../services/api";
import { GRADE_NAMES, statusClass, statusLabel } from "../utils/format";

export default function NewScreening() {
  const [mode, setMode] = useState("individual");
  const [patients, setPatients] = useState([]);
  const [patientId, setPatientId] = useState("");
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [newName, setNewName] = useState("");
  const [bulkFile, setBulkFile] = useState(null);
  const [bulkPreview, setBulkPreview] = useState(null);
  const [bulkResult, setBulkResult] = useState(null);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkError, setBulkError] = useState("");
  const navigate = useNavigate();

  useEffect(() => {
    listPatients()
      .then((rows) => {
        setPatients(rows);
        if (rows[0]) setPatientId(rows[0].patient_id);
      })
      .catch(() => setError("Could not load patients."));
  }, []);

  const onFile = (e) => {
    const f = e.target.files?.[0];
    setFile(f || null);
    setPreview(f ? URL.createObjectURL(f) : "");
  };

  const quickRegister = async () => {
    if (!newName.trim()) return;
    const p = await createPatient({ name: newName.trim(), age: 50, gender: "unspecified" });
    setPatients([p, ...patients]);
    setPatientId(p.patient_id);
    setNewName("");
  };

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    if (!patientId || !file) {
      setError("Select a patient and a retinal image.");
      return;
    }
    setBusy(true);
    try {
      const uploaded = await uploadScreening(patientId, file);
      const analyzed = await analyzeScreening(uploaded.screening_id);
      navigate(`/screenings/${analyzed.screening_id}`);
    } catch (err) {
      setError(err.response?.data?.detail || "Screening failed.");
    } finally {
      setBusy(false);
    }
  };

  const onBulkFile = (event) => {
    const selected = event.target.files?.[0] || null;
    setBulkPreview(null);
    setBulkResult(null);
    setBulkError("");
    if (selected && selected.type !== "application/pdf" && !selected.name.toLowerCase().endsWith(".pdf")) {
      setBulkFile(null);
      setBulkError("Select a PDF file.");
      return;
    }
    if (selected && selected.size > 25 * 1024 * 1024) {
      setBulkFile(null);
      setBulkError("Bulk PDF must be 25 MB or smaller.");
      return;
    }
    setBulkFile(selected);
  };

  const uploadBulk = async (event) => {
    event.preventDefault();
    setBulkError("");
    setBulkPreview(null);
    setBulkResult(null);
    if (!bulkFile) {
      setBulkError("Select a multi-page PDF.");
      return;
    }
    setBulkBusy(true);
    try {
      const preview = await previewBulkPdf(bulkFile);
      setBulkPreview(preview);
    } catch (err) {
      setBulkError(err.response?.data?.detail || "Could not preview the bulk PDF.");
    } finally {
      setBulkBusy(false);
    }
  };

  const eligibleCount = bulkPreview?.entries?.filter(
    (entry) => entry.mapping_status === "READY"
      && entry.validation_status === "READY_FOR_REVIEW",
  ).length || 0;

  const confirmBulk = async () => {
    if (!bulkPreview?.batch_id || eligibleCount === 0) return;
    setBulkError("");
    setBulkBusy(true);
    try {
      const confirmed = await confirmBulkBatch(bulkPreview.batch_id);
      let latest = confirmed;
      if (latest.status === "PROCESSING") {
        latest = await getBulkBatch(bulkPreview.batch_id);
      }
      setBulkResult(latest);
      setBulkPreview(null);
    } catch (err) {
      setBulkError(err.response?.data?.detail || "Could not process the bulk batch.");
    } finally {
      setBulkBusy(false);
    }
  };

  return (
    <div>
      <h1 className="page-title">New screening</h1>
      <div className="screening-tabs" role="tablist" aria-label="Screening type">
        <button
          type="button"
          className={`screening-tab ${mode === "individual" ? "active" : ""}`}
          onClick={() => setMode("individual")}
        >
          Individual Screening
        </button>
        <button
          type="button"
          className={`screening-tab ${mode === "bulk" ? "active" : ""}`}
          onClick={() => setMode("bulk")}
        >
          Bulk PDF Screening
        </button>
      </div>

      {mode === "individual" ? (
        <>
          <p className="lede">Upload a fundus image. Poor-quality images are rejected before AI screening.</p>
          {error && <div className="banner error">{typeof error === "string" ? error : JSON.stringify(error)}</div>}
          <form className="grid-2" onSubmit={submit}>
            <div className="card">
              <div className="field">
                <label>Patient</label>
                <select value={patientId} onChange={(e) => setPatientId(e.target.value)}>
                  {patients.length === 0 && <option value="">No patients — register one</option>}
                  {patients.map((p) => (
                    <option key={p.patient_id} value={p.patient_id}>
                      {p.name} ({p.patient_id})
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Quick register</label>
                <div style={{ display: "flex", gap: 8 }}>
                  <input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="Patient name" />
                  <button type="button" className="btn secondary" onClick={quickRegister}>
                    Add
                  </button>
                </div>
              </div>
              <div className="field">
                <label>Retinal / fundus image (JPG or PNG)</label>
                <input type="file" accept=".jpg,.jpeg,.png,image/jpeg,image/png" onChange={onFile} />
              </div>
              <button className="btn" disabled={busy}>{busy ? "Running quality check and screening…" : "Submit screening"}</button>
            </div>
            <div className="card">
              <h2>Preview</h2>
              {preview ? <img className="preview" src={preview} alt="Selected retinal image preview" /> : <div className="empty">No image selected.</div>}
            </div>
          </form>
        </>
      ) : (
        <div>
          <p className="lede">Upload a digital multi-page PDF. Review every patient-image mapping before processing.</p>
          {bulkError && <div className="banner error">{bulkError}</div>}

          <form className="card" onSubmit={uploadBulk}>
            <div className="field">
              <label>Multi-page patient screening PDF</label>
              <input
                type="file"
                accept=".pdf,application/pdf"
                onChange={onBulkFile}
              />
              {bulkFile && (
                <small className="field-help">
                  {bulkFile.name} · {(bulkFile.size / (1024 * 1024)).toFixed(2)} MB
                </small>
              )}
            </div>
            <button className="btn" disabled={bulkBusy || !bulkFile}>
              {bulkBusy ? "Reading PDF…" : "Preview PDF"}
            </button>
          </form>

          {bulkPreview && (
            <div className="card" style={{ marginTop: 16 }}>
              <h2>Patient preview</h2>
              <p className="lede">
                {bulkPreview.page_count} page(s) · {eligibleCount} eligible record(s)
              </p>
              <div className="bulk-preview-grid">
                {bulkPreview.entries.map((entry) => (
                  <div className="bulk-preview-card" key={entry.page_number}>
                    <div className="bulk-preview-header">
                      <strong>Page {entry.page_number}</strong>
                      <span className={entry.mapping_status === "READY" ? "badge ok" : "badge warn"}>
                        {entry.mapping_status.replaceAll("_", " ")}
                      </span>
                    </div>
                    <p><strong>Patient ID:</strong> {entry.patient_id || "Not identified"}</p>
                    <p><strong>Patient:</strong> {entry.patient_name || "Unknown / not mapped"}</p>
                    <p><strong>Image status:</strong> {entry.validation_status.replaceAll("_", " ")}</p>
                    {entry.preview_image_url ? (
                      <img
                        className="bulk-preview-image"
                        src={bulkPreviewImageUrl(entry.batch_id || bulkPreview.batch_id, entry.page_number)}
                        alt={`Extracted retinal image from page ${entry.page_number}`}
                      />
                    ) : (
                      <div className="empty">No usable preview image.</div>
                    )}
                  </div>
                ))}
              </div>
              <button
                type="button"
                className="btn"
                disabled={bulkBusy || eligibleCount === 0}
                onClick={confirmBulk}
              >
                {bulkBusy ? "Processing batch…" : `Confirm and screen ${eligibleCount} patient(s)`}
              </button>
            </div>
          )}

          {bulkResult && (
            <div className="card" style={{ marginTop: 16 }}>
              <h2>Batch summary</h2>
              {bulkResult.summary && (
                <div className="grid-4 bulk-summary">
                  {[
                    ["Total pages", bulkResult.summary.total_pages],
                    ["Successfully screened", bulkResult.summary.successfully_screened],
                    ["Invalid retinal", bulkResult.summary.invalid_retinal_images],
                    ["Poor quality", bulkResult.summary.poor_quality_images],
                    ["Unknown IDs", bulkResult.summary.unknown_patient_ids],
                    ["Duplicate IDs", bulkResult.summary.duplicate_patient_ids],
                    ["Processing errors", bulkResult.summary.processing_errors],
                    ["Pending", bulkResult.summary.pending],
                  ].map(([label, value]) => (
                    <div className="card stat" key={label}>
                      <h3>{label}</h3>
                      <p>{value}</p>
                    </div>
                  ))}
                </div>
              )}

              <div style={{ overflowX: "auto", marginTop: 16 }}>
                <table>
                  <thead>
                    <tr>
                      <th>Page</th>
                      <th>Patient ID</th>
                      <th>Patient</th>
                      <th>Status</th>
                      <th>DR grade</th>
                      <th>Confidence</th>
                      <th>Doctor review</th>
                      <th>Report</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(bulkResult.entries || []).map((entry) => (
                      <tr key={entry.page_number}>
                        <td>{entry.page_number}</td>
                        <td>{entry.patient_id || "—"}</td>
                        <td>{entry.patient_name || "—"}</td>
                        <td>
                          <span className={statusClass(entry.processing_status || entry.mapping_status)}>
                            {statusLabel(entry.processing_status || entry.mapping_status)}
                          </span>
                        </td>
                        <td>
                          {entry.prediction !== null && entry.prediction !== undefined
                            ? `${entry.prediction} — ${GRADE_NAMES[entry.prediction] || "—"}`
                            : "—"}
                        </td>
                        <td>
                          {entry.confidence !== null && entry.confidence !== undefined
                            ? `${(Number(entry.confidence) * 100).toFixed(1)}%`
                            : "—"}
                        </td>
                        <td>{entry.doctor_review_status || "—"}</td>
                        <td>
                          {entry.report_url ? (
                            <a href={authenticatedReportUrl(entry.report_url)} target="_blank" rel="noreferrer">PDF</a>
                          ) : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
