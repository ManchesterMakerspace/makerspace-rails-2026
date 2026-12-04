namespace :google_events do
  desc 'Refresh staff calendar occurrences and clean up expired private holds'
  task sync: :environment do
    GoogleEventsSyncJob.perform_now
  end
end
