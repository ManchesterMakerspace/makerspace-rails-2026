require 'rails_helper'

RSpec.describe WeeklyUsageReportJob do
  let(:wednesday) { Time.utc(2026, 12, 2, 11) }
  let(:tuesday) { Time.utc(2026, 12, 1, 11) }

  before do
    allow(Service::SlackConnector).to receive(:send_slack_message)
    allow(Service::ErrorReporter).to receive(:notify)
  end

  def switch_on
    SystemConfig.set(SystemConfig::WEEKLY_USAGE_REPORT_ENABLED, 'true')
  end

  def status
    SystemConfig.job_status('weekly_usage_report')
  end

  def run_at(time, **arguments)
    travel_to(time) { described_class.perform_now(**arguments) }
  end

  it 'is off until an admin turns it on' do
    run_at(wednesday, scheduled: true)
    run_at(wednesday)

    expect(Service::SlackConnector).not_to have_received(:send_slack_message)
    expect(status).to include(last_run_status: 'success')
  end

  it 'is not turned on by the Saturday membership report switch' do
    SystemConfig.set(SystemConfig::WEEKLY_MEMBERSHIP_REPORT_ENABLED, 'true')

    run_at(wednesday, scheduled: true)

    expect(Service::SlackConnector).not_to have_received(:send_slack_message)
  end

  it 'posts to the membership channel on a scheduled Wednesday run' do
    switch_on

    run_at(wednesday, scheduled: true)

    expect(Service::SlackConnector).to have_received(:send_slack_message)
      .once.with(a_string_including('actively using the makerspace', '/admin/analytics'), Service::SlackConnector.membership_channel)
    expect(status).to include(last_run_status: 'success')
  end

  it 'does nothing on a scheduled run on any other day, leaving the last status alone' do
    switch_on
    SystemConfig.record_run('weekly_usage_report', success: false)

    run_at(tuesday, scheduled: true)

    expect(Service::SlackConnector).not_to have_received(:send_slack_message)
    expect(status).to include(last_run_status: 'failure')
  end

  it 'posts on any day from Run now' do
    switch_on

    run_at(tuesday)

    expect(Service::SlackConnector).to have_received(:send_slack_message).once
  end

  it 'records a failure and reports it when the post fails' do
    switch_on
    allow(Service::SlackConnector).to receive(:send_slack_message).and_raise('not_in_channel')

    expect { run_at(wednesday, scheduled: true) }.to raise_error('not_in_channel')

    expect(status).to include(last_run_status: 'failure')
    expect(Service::ErrorReporter).to have_received(:notify)
      .with('WeeklyUsageReportJob failed', context: { error: 'not_in_channel' })
  end
end
