import { createSlice, createAsyncThunk } from '@reduxjs/toolkit';
import axiosInstance from '../../api/axiosConfig';

export const fetchNotificationSettings = createAsyncThunk(
  'notifications/fetch',
  async (_, { rejectWithValue }) => {
    try {
      const { data } = await axiosInstance.get('/api/notifications/settings');
      return data;
    } catch (err) {
      return rejectWithValue(err.response?.data || err.message);
    }
  }
);

export const updateNotificationSettings = createAsyncThunk(
  'notifications/update',
  async (settings, { rejectWithValue }) => {
    try {
      const { data } = await axiosInstance.put('/api/notifications/settings', settings);
      return data;
    } catch (err) {
      return rejectWithValue(err.response?.data || err.message);
    }
  }
);

const notificationSlice = createSlice({
  name: 'notifications',
  initialState: {
    settings: { email_alerts: true, sms_alerts: false, frequency: 'daily' },
    isLoading: false,
    isSaving: false,
    error: null,
  },
  reducers: {},
  extraReducers: (builder) => {
    builder
      .addCase(fetchNotificationSettings.fulfilled, (s, a) => {
        s.settings = a.payload;
      })
      .addCase(updateNotificationSettings.pending, (s) => {
        s.isSaving = true;
      })
      .addCase(updateNotificationSettings.fulfilled, (s, a) => {
        s.isSaving = false;
        s.settings = a.payload;
      })
      .addCase(updateNotificationSettings.rejected, (s, a) => {
        s.isSaving = false;
        s.error = a.payload?.detail || 'Failed to save settings';
      });
  },
});

export default notificationSlice.reducer;   