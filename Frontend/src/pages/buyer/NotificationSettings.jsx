import { useEffect } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import { fetchNotificationSettings, updateNotificationSettings } from '../../redux/slices/notificationSlice';

const NotificationSettings = () => {
  const dispatch = useDispatch();
  const { settings, isLoading, isSaving } = useSelector((s) => s.notifications);

  useEffect(() => {
    dispatch(fetchNotificationSettings());
  }, [dispatch]);

  const handleToggle = (key) => {
    const newSettings = { ...settings, [key]: !settings[key] };
    dispatch(updateNotificationSettings(newSettings));
  };

  if (isLoading) return <div className="loading">Loading preferences…</div>;

  return (
    <div className="page-container">
      <div className="listing-form" style={{ maxWidth: '600px', margin: '0 auto' }}>
        <h2>Notification Preferences</h2>
        <p className="form-intro">Manage how ScrapLink alerts you when new matches are found.</p>

        <div className="toggle-group">
          <div className="toggle-item">
            <div>
              <strong>Email Alerts</strong>
              <p className="muted">Receive an email when a new listing matches your requirement.</p>
            </div>
            <label className="switch">
              <input 
                type="checkbox" 
                checked={settings.email_alerts} 
                onChange={() => handleToggle('email_alerts')} 
                disabled={isSaving}
              />
              <span className="slider round"></span>
            </label>
          </div>

          <div className="toggle-item">
            <div>
              <strong>SMS Alerts</strong>
              <p className="muted">Receive a text message for high-priority matches (Coming soon).</p>
            </div>
            <label className="switch">
              <input 
                type="checkbox" 
                checked={settings.sms_alerts} 
                onChange={() => handleToggle('sms_alerts')} 
                disabled={true} 
              />
              <span className="slider round"></span>
            </label>
          </div>
        </div>
      </div>
    </div>
  );
};

export default NotificationSettings;