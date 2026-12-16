import { createBrowserRouter } from 'react-router-dom'
import { AppShell } from './AppShell'
import { HomePage } from '../pages/HomePage'
import { ExplorePage } from '../pages/ExplorePage'
import { TripsPage } from '../pages/TripsPage'
import { TripPage } from '../pages/TripPage'
import { SavedPage } from '../pages/SavedPage'
import { ChatsPage } from '../pages/ChatsPage'
import { LandingPage } from '../pages/LandingPage'
import { ResetPasswordPage } from '../pages/ResetPasswordPage'
import { AuthCallbackPage } from '../pages/AuthCallbackPage'
import { SharedTripPage } from '../pages/SharedTripPage'

export const router = createBrowserRouter([{ path: '/', element: <LandingPage /> }, { path: '/auth/callback', element: <AuthCallbackPage /> }, { path: '/reset-password', element: <ResetPasswordPage /> }, { path: '/shared-trips/:token', element: <SharedTripPage /> }, {
  element: <AppShell />,
  children: [
    { path: '/home', element: <HomePage /> },
    { path: '/explore', element: <ExplorePage /> },
    { path: '/trips', element: <TripsPage /> },
    { path: '/trips/:tripId', element: <TripPage /> },
    { path: '/saved', element: <SavedPage /> },
    { path: '/chats', element: <ChatsPage /> },
  ],
}])
