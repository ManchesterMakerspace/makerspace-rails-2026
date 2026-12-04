class GoogleEventsSyncJob < ApplicationJob
  def perform
    EventsCalendar::Sync.run || raise('Google Calendar is disabled.')
    SystemConfig.record_run('google_events_sync', success: true)
  rescue StandardError => error
    SystemConfig.record_run('google_events_sync', success: false)
    Service::ErrorReporter.notify(error)
    raise
  end
end
