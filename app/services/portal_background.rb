module PortalBackground
  # Complete the CSS named colors for ChunkyPNG 1.4 and correct two legacy RGB values.
  CSS_COLORS = ChunkyPNG::Color::PREDEFINED_COLORS.merge(
    mediumpurple: 0x9370dbff, palevioletred: 0xdb7093ff, rebeccapurple: 0x663399ff
  ).freeze

  def self.hue(value = ENV["BGCOLOR"])
    name = value.to_s.strip.downcase
    color = case name
            when /\A(?:#[0-9a-f]{3}|#?[0-9a-f]{6})\z/
              ChunkyPNG::Color.from_hex(name)
            when /\A[a-z]+\z/
              CSS_COLORS[name.to_sym]
            end
    return unless color

    degrees, saturation = ChunkyPNG::Color.to_hsl(color)
    degrees % 360 unless saturation.zero?
  end
end
