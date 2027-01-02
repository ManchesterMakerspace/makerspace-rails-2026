require "rails_helper"

RSpec.describe SlackCheckoutRequestModal do
  let(:member) { create(:member, :current) }
  let(:shop) { create(:shop, name: "Woodshop") }

  it "builds a required tool selector and an optional 128-character note" do
    tool = create(:tool, shop: shop, name: "Bandsaw", open: false)

    view = described_class.build(shop, member)
    tool_block = view[:blocks].find { |block| block[:block_id] == "tool" }
    note_block = view[:blocks].find { |block| block[:block_id] == "note" }

    expect(view).to include(callback_id: "checkout_request_submit")
    expect(tool_block).not_to include(optional: true)
    expect(tool_block.dig(:element, :type)).to eq("static_select")
    expect(tool_block.dig(:element, :options)).to include(hash_including(value: tool.id.to_s))
    expect(note_block).to include(optional: true)
    expect(note_block.dig(:element, :max_length)).to eq(128)
  end

  it "congratulates the member when all checkout-required tools are covered" do
    tool = create(:tool, shop: shop, open: false)
    create(:tool_checkout, member: member, tool: tool)
    create(:tool, shop: shop, open: true)
    create(:tool, shop: shop, disabled: true, open: false)

    expect { described_class.build(shop, member) }
      .to raise_error(Error::UnprocessableEntity, "Congratulations! You're already checked out on all tools in this shop.")
  end

  it "recognizes open requests for every tool" do
    ToolCheckoutRequest.create!(member: member, tool: create(:tool, shop: shop, open: false), status: "open")

    expect { described_class.build(shop, member) }
      .to raise_error(Error::UnprocessableEntity, "You already have open checkout requests for all tools in this shop.")
  end

  it "keeps the no-tools message when no tool requires checkout" do
    create(:tool, shop: shop, open: true)

    expect { described_class.build(shop, member) }
      .to raise_error(Error::UnprocessableEntity, "This shop has no tools you can request")
  end

  it "does not count a revoked checkout as covering a tool" do
    tool = create(:tool, shop: shop, open: false)
    create(:tool_checkout, member: member, tool: tool, revoked_at: Time.current)

    expect { described_class.build(shop, member) }
      .to raise_error(Error::UnprocessableEntity, "This shop has no tools you can request")
  end
end
