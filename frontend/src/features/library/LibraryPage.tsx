/** Compatibility entry point for callers outside the route table. */
import { useParams } from 'react-router-dom'
import { ProjectListPage } from './ProjectListPage'
import { ProjectLibraryPage } from './ProjectLibraryPage'
export function LibraryPage() {
  const { projectId } = useParams()
  return projectId ? <ProjectLibraryPage /> : <ProjectListPage />
}
