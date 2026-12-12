require "rails_helper"

RSpec.describe PortalBackground do
  describe ".hue" do
    {
      " LightBlue " => 195, "rebeccapurple" => 270, "mediumPurple" => 260,
      "palevioletred" => 340, "#f00" => 0, "#ABC" => 210, " 00FF00 " => 120,
      "#ff00ff" => 300, "ff0004" => 359, "#ff0001" => 0
    }.each do |color, degrees|
      it "uses the rounded hue of #{color.inspect}" do
        expect(described_class.hue(color)).to eq(degrees)
      end
    end

    it "leaves absent, achromatic and unsupported values untinted" do
      [nil, "", " ", "white", "grey", "#000", "cccCCC", "#ffff", "#ff000080",
       "transparent", "currentColor", "0xff0000", "abc", "red;", "rgb(1,2,3)",
       "red\" onload=\"alert(1)", "url(example.org)"].each do |value|
        expect(described_class.hue(value)).to be_nil, "expected no hue for #{value.inspect}"
      end
    end
  end
end
