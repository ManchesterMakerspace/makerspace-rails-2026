# Posts the weekly membership report (Service::WeeklyMembershipReport) while the Portal
# Settings switch is on. scheduled: true is the daily scheduler run, which
# does anything only on Saturdays in Eastern time; Run now (no argument) works on any day.
class WeeklyMembershipReportJob < ApplicationJob
  queue_as :default

  def perform(scheduled: false)
    # Nothing is recorded on the other six days, so they cannot hide a failed Saturday run.
    return if scheduled && !Service::WeeklyMembershipReport.report_day?

    Service::WeeklyMembershipReport.run! if SystemConfig.enabled?(SystemConfig::WEEKLY_MEMBERSHIP_REPORT_ENABLED)
    SystemConfig.record_run('weekly_membership_report', success: true)
  rescue => error
    SystemConfig.record_run('weekly_membership_report', success: false)
    Service::ErrorReporter.notify('WeeklyMembershipReportJob failed', context: { error: error.message })
    raise
  end
end
