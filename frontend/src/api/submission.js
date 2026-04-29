import api from './request'

/** Upload a student submission (.docx + form metadata). */
export function uploadSubmission({ file, conference, committee, studentName, delegateId, paperId = '' }) {
  const fd = new FormData()
  fd.append('file', file)
  fd.append('conference', conference)
  fd.append('committee', committee)
  fd.append('student_name', studentName)
  fd.append('delegate_id', delegateId)
  if (paperId) {
    fd.append('paper_id', paperId)
  }
  return api.post('/v3/submissions/upload', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 60_000,
  })
}

/** Fetch available conference & committee options for the form dropdowns. */
export function fetchSubmissionOptions() {
  return api.get('/v3/submissions/options')
}
