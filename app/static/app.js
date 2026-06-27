const state = {
  panStatus: "",
  panConfidence: "",
  panSources: [],
  assetStatus: "",
  assetAssessments: {},
  overallAsset: {
    category: "Not assessed",
    confidence: "-",
    reason: "AI output is a review aid and should be manually confirmed.",
  },
};

const $ = (id) => document.getElementById(id);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

function selectedRadio(name) {
  const checked = document.querySelector(`input[name="${name}"]:checked`);
  return checked ? checked.value : "";
}

function setBusy(button, busy, text) {
  button.disabled = busy;
  if (text) button.textContent = text;
}

function setMessage(id, message, isError = false) {
  const element = $(id);
  element.textContent = message;
  element.classList.toggle("error", isError);
}

function showJson(id, value) {
  $(id).textContent = JSON.stringify(value, null, 2);
}

async function postForm(url, formData) {
  const response = await fetch(url, { method: "POST", body: formData });
  const payload = await response.json();
  if (!response.ok) {
    throw new Error(payload.error || "Request failed");
  }
  return payload;
}

$("extractPan").addEventListener("click", async () => {
  const panFiles = [
    ...Array.from($("panFront").files).map((file) => ["pan_front", file]),
    ...Array.from($("panBack").files).map((file) => ["pan_back", file]),
    ...Array.from($("panCombined").files).map((file) => ["pan_combined", file]),
  ];
  if (panFiles.length === 0) {
    setMessage("panStatus", "Please choose a PAN front, back, combined image, or PDF first.", true);
    return;
  }

  const button = $("extractPan");
  const form = new FormData();
  for (const [fieldName, file] of panFiles) {
    form.append(fieldName, file);
  }

  setBusy(button, true, "Extracting...");
  setMessage("panStatus", "Processing PAN image temporarily...");

  try {
    const result = await postForm("/api/pan/extract", form);
    console.log("PAN API response", result);
    showJson("panApiResponse", result);
    $("panNumber").value = result.pan_number || "";
    $("fullName").value = result.full_name || "";
    $("fatherName").value = result.father_name || "";
    $("dateOfBirth").value = result.date_of_birth || "";
    state.panStatus = result.status || "success";
    state.panConfidence = result.confidence || "Low";
    state.panSources = Array.isArray(result.sources) ? result.sources : [];
    setMessage(
      "panStatus",
      `PAN extraction ${state.panStatus}. Files processed: ${panFiles.length}. Confidence: ${state.panConfidence}.`
    );
  } catch (error) {
    state.panStatus = "failed";
    showJson("panApiResponse", { error: error.message });
    setMessage("panStatus", error.message, true);
  } finally {
    setBusy(button, false, "Extract Details");
  }
});

$("assessAsset").addEventListener("click", async () => {
  const groups = [
    ["house_images", $("houseImages").files],
    ["shop_images", $("shopImages").files],
    ["vehicle_images", $("vehicleImages").files],
    ["other_images", $("otherImages").files],
  ];
  const totalFiles = groups.reduce((count, [, files]) => count + files.length, 0);
  if (totalFiles === 0) {
    setMessage("overallAssetReason", "Please choose at least one asset image.", true);
    return;
  }

  const button = $("assessAsset");
  const form = new FormData();
  for (const [fieldName, files] of groups) {
    for (const file of files) {
      form.append(fieldName, file);
    }
  }

  setBusy(button, true, "Assessing...");
  setMessage("overallAssetReason", "Processing asset images temporarily...");

  try {
    const result = await postForm("/api/assets/assess", form);
    console.log("Asset API response", result);
    showJson("assetApiResponse", result);
    state.overallAsset = result.overall || state.overallAsset;
    state.assetAssessments = result.categories || {};
    state.assetStatus = result.status || "success";
    renderAssetAssessment();
  } catch (error) {
    state.assetStatus = "failed";
    showJson("assetApiResponse", { error: error.message });
    setMessage("overallAssetReason", error.message, true);
  } finally {
    setBusy(button, false, "Run Assessment");
  }
});

function renderAssetAssessment() {
  const finalCategory = $("finalReviewerCategory").value;
  $("overallAssetCategory").textContent =
    finalCategory || state.overallAsset.category || "Unclear / needs manual review";
  $("overallAssetConfidence").textContent = state.overallAsset.confidence || "Low";
  $("overallAssetReason").textContent = state.overallAsset.reason || "Manual confirmation recommended.";
  $("overallAssetReason").classList.remove("error");

  const container = $("categoryAssessments");
  container.innerHTML = "";
  const categoryOrder = ["house", "shop", "vehicle", "other"];
  for (const category of categoryOrder) {
    const assessment = state.assetAssessments[category];
    if (!assessment) continue;

    const article = document.createElement("article");
    article.className = "category-card";
    const detectedAssets = Array.isArray(assessment.detected_assets) ? assessment.detected_assets : [];
    const indicators = Array.isArray(assessment.quality_indicators) ? assessment.quality_indicators : [];
    const uncertainties = Array.isArray(assessment.uncertainties) ? assessment.uncertainties : [];
    const observations = Array.isArray(assessment.observations) ? assessment.observations : [];
    article.innerHTML = `
      <div class="category-card-head">
        <div>
          <p class="label">${category}</p>
          <strong>${assessment.category || "Unclear / needs manual review"}</strong>
        </div>
        <span>${assessment.confidence || "Low"}</span>
      </div>
      <div class="mini-facts">
        <span>${assessment.image_count || 0} image(s)</span>
        <span>${assessment.condition || "Condition unclear"}</span>
      </div>
      <p class="hint">${assessment.reason || ""}</p>
      ${renderListBlock("Detected", detectedAssets)}
      ${renderListBlock("Indicators", indicators)}
      ${renderListBlock("Uncertainties", uncertainties)}
      ${renderListBlock("Observations", observations)}
    `;
    container.appendChild(article);
  }
}

function renderListBlock(title, values) {
  if (!values.length) return "";
  const items = values.map((value) => `<li>${escapeHtml(value)}</li>`).join("");
  return `<div class="detail-list"><p class="label">${title}</p><ul>${items}</ul></div>`;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

const progressLinks = $$(".progress-link");
const workflowSections = $$(".workflow-section");

for (const link of progressLinks) {
  link.addEventListener("click", () => {
    const target = $(link.dataset.target);
    if (!target) return;
    target.scrollIntoView({ behavior: "smooth", block: "start" });
    setActiveWorkflowLink(link.dataset.target);
  });
}

function setActiveWorkflowLink(sectionId) {
  for (const link of progressLinks) {
    link.classList.toggle("active", link.dataset.target === sectionId);
  }
}

if ("IntersectionObserver" in window) {
  const observer = new IntersectionObserver(
    (entries) => {
      const visible = entries
        .filter((entry) => entry.isIntersecting)
        .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
      if (visible) setActiveWorkflowLink(visible.target.id);
    },
    { rootMargin: "-20% 0px -60% 0px", threshold: [0.2, 0.5, 0.8] }
  );
  for (const section of workflowSections) observer.observe(section);
}

$("finalReviewerCategory").addEventListener("change", renderAssetAssessment);

$("saveSubmission").addEventListener("click", async () => {
  if (!$("mobileNumber").value.trim()) {
    setMessage("saveStatus", "Mobile number is required.", true);
    return;
  }
  if (!$("consent").checked) {
    setMessage("saveStatus", "Consent is required before saving.", true);
    return;
  }

  const payload = {
    mobile_number: $("mobileNumber").value.trim(),
    consent: $("consent").checked,
    pan_number: $("panNumber").value.trim(),
    full_name: $("fullName").value.trim(),
    father_name: $("fatherName").value.trim(),
    date_of_birth: $("dateOfBirth").value.trim(),
    pan_confidence: state.panConfidence,
    pan_status: state.panStatus,
    pan_sources: state.panSources,
    pan_confirmation_status: selectedRadio("panConfirmation"),
    asset_type: "multiple",
    asset_category: $("finalReviewerCategory").value || state.overallAsset.category,
    asset_confidence: state.overallAsset.confidence,
    asset_observations: Object.values(state.assetAssessments).flatMap((assessment) => assessment.observations || []),
    asset_reason: state.overallAsset.reason,
    asset_status: state.assetStatus,
    asset_assessments: state.assetAssessments,
    overall_asset_category: $("finalReviewerCategory").value || state.overallAsset.category,
    overall_asset_confidence: state.overallAsset.confidence,
    overall_asset_reason: state.overallAsset.reason,
    asset_confirmation_status: selectedRadio("assetConfirmation"),
    final_reviewer_category: $("finalReviewerCategory").value,
    final_reviewer_reason: $("finalReviewerReason").value.trim(),
    reviewer_feedback: $("reviewerFeedback").value.trim(),
  };

  const button = $("saveSubmission");
  setBusy(button, true, "Saving...");

  try {
    const response = await fetch("/api/submissions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Save failed");
    setMessage("saveStatus", `Saved submission ${result.id}.`);
    await loadSubmissions();
  } catch (error) {
    setMessage("saveStatus", error.message, true);
  } finally {
    setBusy(button, false, "Save Confirmed Profile");
  }
});

$("loadSubmissions").addEventListener("click", loadSubmissions);

async function loadSubmissions() {
  const button = $("loadSubmissions");
  setBusy(button, true, "Loading...");
  setMessage("submissionsStatus", "Loading saved records...");

  try {
    const response = await fetch("/api/submissions?limit=20");
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not load submissions");
    renderSubmissions(result.submissions || []);
    setMessage("submissionsStatus", `Loaded ${(result.submissions || []).length} saved record(s).`);
  } catch (error) {
    setMessage("submissionsStatus", error.message, true);
  } finally {
    setBusy(button, false, "Refresh");
  }
}

function renderSubmissions(submissions) {
  const container = $("submissionsList");
  container.innerHTML = "";
  if (submissions.length === 0) {
    container.innerHTML = '<p class="hint">No saved submissions yet.</p>';
    return;
  }

  for (const submission of submissions) {
    const card = document.createElement("article");
    card.className = "submission-card";
    const categories = Object.entries(submission.asset_assessments || {})
      .map(([name, item]) => `${name}: ${item.category || "Unclear"}`)
      .join(" | ");

    card.innerHTML = `
      <div class="submission-card-head">
        <div>
          <strong>${submission.full_name || "Unnamed customer"}</strong>
          <p class="hint">${submission.created_at || ""}</p>
        </div>
        <span>${submission.final_reviewer_category || submission.overall_asset_category || submission.asset_category || "Not assessed"}</span>
      </div>
      <div class="submission-meta">
        <span>Mobile: ${submission.mobile_number_masked || "-"}</span>
        <span>PAN: ${submission.pan_number_masked || "-"}</span>
        <span>DOB: ${submission.date_of_birth || "-"}</span>
      </div>
      <p class="hint">PAN confirmation: ${submission.pan_confirmation_status || "-"} | Asset confirmation: ${submission.asset_confirmation_status || "-"}</p>
      <p class="hint">${submission.overall_asset_reason || submission.asset_reason || ""}</p>
      <p class="hint">${categories}</p>
    `;
    container.appendChild(card);
  }
}

loadSubmissions();
