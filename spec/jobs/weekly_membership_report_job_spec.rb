require 'rails_helper'

RSpec.describe WeeklyMembershipReportJob do
  let(:saturday) { Time.utc(2026, 11, 28, 11) }
  let(:wednesday) { Time.utc(2026, 11, 25, 11) }

  before do
    allow(Service::SlackConnector).to receive(:send_slack_message)
    allow(Service::ErrorReporter).to receive(:notify)
  end

  def switch_on
    SystemConfig.set(SystemConfig::WEEKLY_MEMBERSHIP_REPORT_ENABLED, 'true')
  end

  def status
    SystemConfig.job_status('weekly_membership_report')
  end

  def run_at(time, **arguments)
    travel_to(time) do
      create(:member, expirationTime: (time + 3.days).to_i * 1000)
      described_class.perform_now(**arguments)
    end
  end

  it 'is off until an admin turns it on' do
    run_at(saturday, scheduled: true)
    run_at(saturday)

    expect(Service::SlackConnector).not_to have_received(:send_slack_message)
    expect(status).to include(last_run_status: 'success')
  end

  it 'posts on a scheduled Saturday run' do
    switch_on

    run_at(saturday, scheduled: true)

    [Service::SlackConnector.membership_channel, Service::SlackConnector.members_relations_channel].each do |channel|
      expect(Service::SlackConnector).to have_received(:send_slack_message).once.with(an_instance_of(Array), channel)
    end
    expect(status).to include(last_run_status: 'success')
  end

  it 'does nothing on a scheduled run on any other day, leaving the last status alone' do
    switch_on
    SystemConfig.record_run('weekly_membership_report', success: false)

    run_at(wednesday, scheduled: true)

    expect(Service::SlackConnector).not_to have_received(:send_slack_message)
    expect(status).to include(last_run_status: 'failure')
  end

  it 'posts on any day from Run now' do
    switch_on

    run_at(wednesday)

    expect(Service::SlackConnector).to have_received(:send_slack_message).twice
  end

  it 'records a failure when only one channel refuses the post, having posted to the other' do
    switch_on
    allow(Service::SlackConnector).to receive(:send_slack_message)
      .with(anything, Service::SlackConnector.membership_channel).and_raise('not_in_channel')

    expect { run_at(saturday, scheduled: true) }.to raise_error(/not_in_channel/)

    expect(Service::SlackConnector).to have_received(:send_slack_message)
      .with(anything, Service::SlackConnector.members_relations_channel)
    expect(status).to include(last_run_status: 'failure')
  end

  it 'records a failure and reports it when the posts fail' do
    switch_on
    allow(Service::SlackConnector).to receive(:send_slack_message).and_raise('Slack down')

    expect { run_at(saturday, scheduled: true) }.to raise_error(Service::WeeklyMembershipReport::DeliveryError)

    expect(status).to include(last_run_status: 'failure')
    expect(Service::ErrorReporter).to have_received(:notify)
      .with('WeeklyMembershipReportJob failed', context: { error: a_string_including('Slack down') })
  end
end
