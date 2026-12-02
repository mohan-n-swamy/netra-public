/**
 * Project Netra — share Form-uploaded grooming photos with the audit service account.
 *
 * WHY: the Daily Grooming Audit Google Form stores each uploaded photo in a
 * "(File responses)" folder owned by staff1@ops.example.org. The files
 * are link-shared only, so the Netra service account cannot resolve the sheet's
 * `open?id=` links. This script grants that SA read access to every upload —
 * once for the backlog, and automatically for every new submission.
 *
 * WHO RUNS THIS: staff1@ops.example.org (the form/file owner), in
 * Google Apps Script (script.google.com), bound to or standalone with Drive
 * access. Run `backfillShareAll()` once, then `installOnSubmitTrigger()` once.
 *
 * SAFETY: grants VIEW (reader) only. Never changes ownership, never deletes,
 * never edits. Idempotent — re-running skips files already shared.
 */

// The Netra audit service account (reader). Confirmed in use by the puller.
var NETRA_SA_EMAIL = 'service-reader@example-project.iam.gserviceaccount.com';

// The "(File responses)" folders that hold the uploads. Add every grooming
// form's response folder id here. (Found via Drive search "(File responses)".)
var RESPONSE_FOLDER_IDS = [
  'YOUR_GOOGLE_RESOURCE_ID', // Full Grooming Image
  'YOUR_GOOGLE_RESOURCE_ID', // Finger and Nails Close Up
  // add other form-response folders (NCR, etc.) as needed:
  // 'YOUR_GOOGLE_RESOURCE_ID',
];

/**
 * ONE-TIME backlog: share every file already in the response folders with the SA.
 * Re-runnable. Logs counts. Safe for large folders (paginates).
 */
function backfillShareAll() {
  var shared = 0, skipped = 0, failed = 0;
  RESPONSE_FOLDER_IDS.forEach(function (folderId) {
    var folder;
    try { folder = DriveApp.getFolderById(folderId); }
    catch (e) { Logger.log('SKIP folder ' + folderId + ': ' + e); return; }
    var files = folder.getFiles();
    while (files.hasNext()) {
      var f = files.next();
      try {
        if (_alreadyShared(f)) { skipped++; continue; }
        f.addViewer(NETRA_SA_EMAIL);
        shared++;
      } catch (e) {
        failed++;
        Logger.log('FAIL share ' + f.getName() + ': ' + e);
      }
    }
  });
  Logger.log('backfill done — shared=' + shared + ' already=' + skipped + ' failed=' + failed);
}

/**
 * Install an on-form-submit trigger so EVERY future upload is shared with the SA
 * automatically. Run once. (Bind this script to the Form, or set the form id.)
 */
function installOnSubmitTrigger() {
  // Remove any duplicate triggers for this handler first (idempotent).
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'onGroomingFormSubmit') ScriptApp.deleteTrigger(t);
  });
  // If this script is BOUND to the form, FormApp.getActiveForm() works.
  // Otherwise replace with FormApp.openById('<FORM_ID>').
  var form = FormApp.getActiveForm();
  ScriptApp.newTrigger('onGroomingFormSubmit').forForm(form).onFormSubmit().create();
  Logger.log('on-submit trigger installed');
}

/**
 * Trigger handler: on each submission, share the newly uploaded file(s) with the SA.
 * Form file-upload answers expose the uploaded file ids.
 */
function onGroomingFormSubmit(e) {
  try {
    var resp = e.response;
    var items = resp.getItemResponses();
    items.forEach(function (ir) {
      var resp = ir.getResponse();
      // file-upload answers return an array of file ids
      if (Array.isArray(resp)) {
        resp.forEach(function (fileId) { _shareFile(fileId); });
      }
    });
  } catch (err) {
    Logger.log('onFormSubmit error: ' + err);
  }
}

function _shareFile(fileId) {
  try {
    var f = DriveApp.getFileById(fileId);
    if (!_alreadyShared(f)) f.addViewer(NETRA_SA_EMAIL);
  } catch (e) {
    Logger.log('share file ' + fileId + ' failed: ' + e);
  }
}

function _alreadyShared(file) {
  var viewers = file.getViewers();
  for (var i = 0; i < viewers.length; i++) {
    if (viewers[i].getEmail() === NETRA_SA_EMAIL) return true;
  }
  return false;
}
