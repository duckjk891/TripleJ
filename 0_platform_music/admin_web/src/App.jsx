import { HashRouter, Routes, Route, Navigate } from 'react-router-dom';
import { AuthProvider, useAuth } from './auth';
import Layout from './components/Layout';
import { DialogHost } from './components/dialog';
import LoginPage from './pages/Login';
import DashboardPage from './pages/Dashboard';
import ReportsPage from './pages/Reports';
import TracksPage from './pages/Tracks';
import AgeRatingsPage from './pages/AgeRatings';
import CarolPage from './pages/Carol';
import UsersPage from './pages/Users';
import ItemsPage from './pages/Items';
import BrandsPage from './pages/Brands';
import HealthPage from './pages/Health';
import AnalyticsPage from './pages/Analytics';
import AcquisitionPage from './pages/Acquisition';
import YoutubePage from './pages/Youtube';
import StarsPage from './pages/Stars';
import MessagesPage from './pages/Messages';
import FeedsPage from './pages/Feeds';
import DiaryPage from './pages/Diary';
import IssuesPage from './pages/Issues';
import LogsPage from './pages/Logs';
import InquiriesPage from './pages/Inquiries';

function Protected({ children }) {
  const { isAuthed } = useAuth();
  if (!isAuthed) return <Navigate to="/login" replace />;
  return <Layout>{children}</Layout>;
}

export default function App() {
  return (
    <AuthProvider>
      <DialogHost />
      <HashRouter>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/" element={<Protected><DashboardPage /></Protected>} />
          <Route path="/reports" element={<Protected><ReportsPage /></Protected>} />
          <Route path="/tracks" element={<Protected><TracksPage /></Protected>} />
          <Route path="/age-ratings" element={<Protected><AgeRatingsPage /></Protected>} />
          <Route path="/carol" element={<Protected><CarolPage /></Protected>} />
          <Route path="/users" element={<Protected><UsersPage /></Protected>} />
          <Route path="/items" element={<Protected><ItemsPage /></Protected>} />
          <Route path="/brands" element={<Protected><BrandsPage /></Protected>} />
          <Route path="/health" element={<Protected><HealthPage /></Protected>} />
          <Route path="/analytics" element={<Protected><AnalyticsPage /></Protected>} />
          <Route path="/acquisition" element={<Protected><AcquisitionPage /></Protected>} />
          <Route path="/youtube" element={<Protected><YoutubePage /></Protected>} />
          <Route path="/stars" element={<Protected><StarsPage /></Protected>} />
          <Route path="/messages" element={<Protected><MessagesPage /></Protected>} />
          <Route path="/feeds" element={<Protected><FeedsPage /></Protected>} />
          <Route path="/diary" element={<Protected><DiaryPage /></Protected>} />
          <Route path="/issues" element={<Protected><IssuesPage /></Protected>} />
          <Route path="/logs" element={<Protected><LogsPage /></Protected>} />
          <Route path="/inquiries" element={<Protected><InquiriesPage /></Protected>} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </HashRouter>
    </AuthProvider>
  );
}
