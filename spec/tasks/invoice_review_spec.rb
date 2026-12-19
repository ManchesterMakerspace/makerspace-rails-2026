require 'rails_helper'
require 'rake'

RSpec.describe 'invoice_review' do
  let(:task) { Rake::Task['invoice_review'] }
  let(:slack) { Service::SlackConnector }
  let(:base_url) { Rails.configuration.x.app_base_url }

  before do
    Rails.application.load_tasks unless Rake::Task.task_defined?('invoice_review')
    task.reenable
    allow(slack).to receive(:treasurer_channel).and_return('finance')
    allow(slack).to receive(:send_slack_messages)
    allow(slack).to receive(:send_slack_message)
  end

  after { task.reenable }

  it 'sends one report on production Sundays with zero totals and no empty optional sections' do
    allow(Rails.env).to receive(:production?).and_return(true)
    allow(Date).to receive(:today).and_return(Date.new(2026, 12, 13))

    task.invoke

    expect(slack).to have_received(:send_slack_messages).with([
      "*Weekly Invoice Review*",
      "",
      "*Last 7 days*",
      "Created · 0 invoices · *$0.00*",
      "Settled · 0 invoices · *$0.00*",
      "",
      "*Past due · 0 invoices · $0.00*"
    ], 'finance').once
  end

  it 'uses rolling creation and settlement dates but keeps older past-due invoices' do
    member = create(:member, :current, firstname: 'Alex', lastname: 'Morgan')
    [2297.08, 0.10, 0.20].each do |amount|
      create(:settled_invoice, member: member, amount: amount, created_at: 2.weeks.ago, settled_at: 1.day.ago)
    end
    create(:settled_invoice, member: member, amount: 99, created_at: 2.weeks.ago, settled_at: 8.days.ago)
    create(:invoice, member: member, amount: 55, created_at: 2.weeks.ago, due_date: 8.days.ago)
    create(:invoice, amount: 2600.39, created_at: 1.day.ago)

    task.invoke

    expect(slack).to have_received(:send_slack_messages).with([
      "*Weekly Invoice Review*",
      "",
      "*Last 7 days*",
      "Created · 1 invoice · *$2,600.39*",
      "Settled · 3 invoices · *$2,297.38*",
      "",
      "*Past due · 1 invoice · $55.00*",
      "• <#{base_url}/members/#{member.id}|Alex Morgan> · 1 invoice · $55.00"
    ], 'finance')
  end

  it 'orders linked members by subtotal then name and combines deleted accounts last in each section' do
    zoe = create(:member, firstname: 'Zoe', lastname: 'Gray')
    ben = create(:member, firstname: 'Ben', lastname: 'Lee')
    amy = create(:member, firstname: 'amy', lastname: 'Reed')
    deleted = create(:member)
    other_deleted = create(:member)
    payments = [[ben, 55], [amy, 55], [zoe, 85.10], [zoe, 14.90],
                [deleted, 1000.01], [deleted, 130], [other_deleted, 4.99]]
    payments.each_with_index do |(member, amount), index|
      create(:invoice, member: member, amount: amount, created_at: 2.weeks.ago, transaction_id: "txn_#{index}")
    end
    [zoe, deleted].each do |member|
      create(:settled_invoice, member: member, amount: 65, created_at: 3.weeks.ago,
             settled_at: 2.weeks.ago, refund_requested: 10.days.ago)
    end
    deleted.destroy
    other_deleted.destroy

    task.invoke

    expect(slack).to have_received(:send_slack_messages).with([
      "*Weekly Invoice Review*",
      "",
      "*Last 7 days*",
      "Created · 0 invoices · *$0.00*",
      "Settled · 0 invoices · *$0.00*",
      "",
      "*Past due · 0 invoices · $0.00*",
      "",
      "*Paid, awaiting settlement · 7 invoices · $1,345.00*",
      "• <#{base_url}/members/#{zoe.id}|Zoe Gray> · 2 invoices · $100.00",
      "• <#{base_url}/members/#{amy.id}|amy Reed> · 1 invoice · $55.00",
      "• <#{base_url}/members/#{ben.id}|Ben Lee> · 1 invoice · $55.00",
      "• 2 deleted members · 3 invoices · $1,135.00",
      "",
      "*Refund requests awaiting response · 2 invoices · $130.00*",
      "• <#{base_url}/members/#{zoe.id}|Zoe Gray> · 1 invoice · $65.00",
      "• 1 deleted member · 1 invoice · $65.00"
    ], 'finance')
  end

  it 'keeps invoices with missing data separate from deleted accounts and escapes Slack link labels' do
    member = create(:member, firstname: 'Sam', lastname: 'A & B')
    Invoice.collection.insert_many([
      { member_id: member.id, transaction_id: 'linked', amount: 0.10 },
      { member_id: member.id, transaction_id: 'linked_2', amount: 0.20 },
      { member_id: member.id, transaction_id: 'missing_amount', amount: nil, created_at: Time.current },
      { transaction_id: 'missing_member', amount: 15.50 },
      { member_id: BSON::ObjectId.new, transaction_id: 'deleted', amount: 20.00 }
    ])

    task.invoke

    expect(slack).to have_received(:send_slack_messages).with([
      "*Weekly Invoice Review*",
      "",
      "*Last 7 days*",
      "Created · 1 invoice · *$0.00*",
      "Settled · 0 invoices · *$0.00*",
      "",
      "*Past due · 0 invoices · $0.00*",
      "",
      "*Paid, awaiting settlement · 5 invoices · $35.80*",
      "• <#{base_url}/members/#{member.id}|Sam A &amp; B> · 3 invoices · $0.30",
      "• No member ID · 1 invoice · $15.50",
      "• 1 deleted member · 1 invoice · $20.00"
    ], 'finance')
  end

  it 'skips the report on production weekdays' do
    allow(Rails.env).to receive(:production?).and_return(true)
    allow(Date).to receive(:today).and_return(Date.new(2026, 12, 14))

    task.invoke

    expect(slack).not_to have_received(:send_slack_messages)
  end

  it 'reports delivery errors to the logs channel and re-raises them' do
    allow(slack).to receive(:logs_channel).and_return('logs')
    allow(slack).to receive(:send_slack_messages).and_raise('delivery failed')

    expect { task.invoke }.to raise_error(RuntimeError, 'delivery failed')
    expect(slack).to have_received(:send_slack_message).with(a_string_starting_with("delivery failed\n"), 'logs')
  end
end
