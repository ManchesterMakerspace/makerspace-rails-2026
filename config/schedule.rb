# Use this file to easily define all of your cron jobs.
#
# It's helpful, but not entirely necessary to understand cron before proceeding.
# http://en.wikipedia.org/wiki/Cron

# Example:
#
#set :output, "dump/cron_log.log"
#
# every 2.hours do
#   command "/usr/bin/some_great_command"
#   runner "MyModel.some_method"
#   rake "some:great:rake:task"
# end
#
# every 4.days do
#   runner "AnotherModel.prune_old_records"
# end

# Learn more: http://github.com/javan/whenever

every 10.minutes do
  runner 'FixTicketDeliveryRecoveryJob.perform_later'
  runner 'ReservationAttendanceReceipt.retry_pending!'
end

every 1.minute do
  runner 'EventbriteRecoveryJob.perform_now'
  runner 'MembershipPaidResetJob.perform_now'
end

every :day, at: '2am' do
  rake "db:backup"
end

every :day, at: '7am' do
  runner "SlackProfileSyncJob.perform_later"
end

every 1.month, at: '3:15am' do
  rake "slack:refresh_public_channel_cache"
end

every 1.hour do
  runner "ToolPhotoValidationJob.perform_now"
  runner "MemberProvisioningReconciliationJob.perform_now"
end

every '0 8 1 * *' do
  runner 'CardExpirationCheckJob.perform_later'
end

every :day, at: '8am' do
  runner "VolunteerEventReminderJob.perform_later"
end

every :day, at: '9am' do
  runner "MembershipExpirationNoticeJob.perform_later"
end

every :day, at: '9:30am' do
  runner "MemberReminderJob.perform_later"
end

# The checkout request jobs below are given in UTC, the server's time zone: 12:30 UTC is
# 8:30 am Eastern and 14:30 UTC is 10:30 am Eastern during daylight saving time (an hour
# earlier in Eastern time otherwise).
every :day, at: '12:30pm' do
  runner "CheckoutRequestReminderJob.perform_later"
end

every :day, at: '2:30pm' do
  runner "CheckoutRequestDigestJob.perform_later"
end

# Daily, but it posts only on Saturdays (Eastern) and only while switched on in Portal
# Settings. 11:00 UTC is 7:00 am Eastern during daylight saving time and 6:00 am otherwise.
every :day, at: '11am' do
  runner "WeeklyMembershipReportJob.perform_later(scheduled: true)"
end

# Daily, but it posts only on Wednesdays (Eastern) and only while switched on in Portal Settings.
every :day, at: '11am' do
  runner "WeeklyUsageReportJob.perform_later(scheduled: true)"
end

every :day, at: '9:15am' do
  runner "FixTicketAssigneeExpirationJob.perform_later"
end

every 5.minutes do
  runner "GiftCertificateReconciliationJob.perform_later"
end
