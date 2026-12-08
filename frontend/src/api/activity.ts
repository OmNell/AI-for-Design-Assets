import { requestResponse } from './client'

export const reportActivity = () => requestResponse('/api/usage/activity', { method: 'POST' })
