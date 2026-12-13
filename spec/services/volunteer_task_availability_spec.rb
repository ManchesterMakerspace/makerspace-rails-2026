require 'rails_helper'

RSpec.describe VolunteerTaskAvailability do
  let(:member) { create(:member, :current) }
  let(:shop) { create(:shop) }
  let(:tool) { create(:tool, shop: shop) }

  around do |example|
    # Thursday in Manchester, Friday UTC.
    travel_to(Time.utc(2026, 11, 20, 1)) { example.run }
  end

  def bounty(**attributes)
    VolunteerTask.create!({ title: 'Inspection', description: 'Inspect equipment', shop_id: shop.id,
      affected_tool_ids: [tool.id] }.merge(attributes))
  end

  it 'offers only explicitly affected parents available today in task order' do
    plain = bounty
    reusable = bounty(status: 'reusable')
    repeatable = bounty(status: 'repeatable', day_of_week: 4)
    recurring = bounty(status: 'recurring', days: 2, next_available: VolunteerTask.business_date)
    excluded = [
      bounty(status: 'claimed'), bounty(status: 'cancelled'), bounty(parent_task_id: reusable.id),
      bounty(status: 'repeatable', day_of_week: 5),
      bounty(status: 'recurring', days: 2, next_available: VolunteerTask.business_date + 1)
    ]
    bounty(affected_tool_ids: [], prerequisite_tool_ids: [tool.id.to_s])
    expected = [plain, reusable, repeatable, recurring]
    expect(described_class.for_tool(tool, nil)).to eq(expected)
    expect(described_class.for_tool(tool, member)).to eq(expected)
    expected.each { |task| expect(described_class.claimable_by?(task, member)).to be(true) }
    excluded.each { |task| expect(described_class.claimable_by?(task, member)).to be(false) }
  end

  it 'honors prior reusable claims without blocking repeatable claims or guests' do
    reusable = bounty(status: 'reusable')
    repeatable = bounty(status: 'repeatable')
    child = reusable.claim!(member)
    repeatable.claim!(member)
    %w[claimed pending completed].each do |status|
      child.set(status: status)
      expect(described_class.for_tool(tool, member)).to eq([repeatable])
      expect(described_class.claimable_by?(reusable, member)).to be(false)
    end
    expect(described_class.for_tool(tool, nil)).to eq([reusable, repeatable])
    child.set(status: 'denied')
    expect(described_class.for_tool(tool, member)).to eq([reusable, repeatable])
  end

  it 'checks active repair tickets, reporter identity, and ordinary versus linked prerequisites' do
    admin = create(:member, :current, :admin)
    required = create(:tool, shop: shop)
    ordinary = bounty(prerequisite_tool_ids: [required.id.to_s])
    linked = bounty(ticket_id: create(:fix_ticket, reporter_id: member.id).id, prerequisite_tool_ids: [required.id.to_s])
    bounty(ticket_id: create(:fix_ticket, status: 'resolved').id)
    expect(described_class.for_tool(tool, nil)).to eq([ordinary, linked])
    expect(described_class.for_tool(tool, member)).to be_empty
    expect(described_class.for_tool(tool, admin)).to eq([ordinary])
    create(:tool_checkout, member: member, tool: required)
    create(:tool_checkout, member: admin, tool: required)
    expect(described_class.for_tool(tool, member)).to eq([ordinary])
    expect(described_class.for_tool(tool, admin)).to eq([ordinary, linked])
    member.set(expirationTime: 1.day.ago.to_i * 1000)
    expect(described_class.for_tool(tool, member)).to be_empty
    expect(described_class.claimable_by?(ordinary, member)).to be(false)
  end

  it 'does not surface a moved, hidden, or hidden-shop tool' do
    bounty
    tool.set(disabled: true)
    expect(described_class.for_tool(tool, nil)).to be_empty
    tool.set(disabled: false)
    shop.set(disabled: true)
    expect(described_class.for_tool(tool.reload, nil)).to be_empty
    tool.set(shop_id: create(:shop).id)
    expect(described_class.for_tool(tool.reload, member)).to be_empty
  end
end
