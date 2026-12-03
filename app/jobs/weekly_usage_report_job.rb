# Posts the Wednesday usage report (Service::WeeklyUsageReport) to the membership channel while
# the Portal Settings switch is on. scheduled: true is the daily scheduler run, which does
# anything only on Wednesdays in Eastern time; Run now (no argument) works on any day.
class WeeklyUsageReportJob < ApplicationJob
  queue_as :default

  def perform(scheduled: false)
    # Nothing is recorded on the other six days, so they cannot hide a failed Wednesday run.
    return if scheduled && !Service::WeeklyUsageReport.report_day?

    Service::WeeklyUsageReport.run! if SystemConfig.enabled?(SystemConfig::WEEKLY_USAGE_REPORT_ENABLED)
    SystemConfig.record_run('weekly_usage_report', success: true)
  rescue => error
    SystemConfig.record_run('weekly_usage_report', success: false)
    Service::ErrorReporter.notify('WeeklyUsageReportJob failed', context: { error: error.message })
    raise
  end
end
