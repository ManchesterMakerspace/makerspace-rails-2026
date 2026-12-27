module GiftCertificates
  # Single landscape letter page. Keep the secret and QR in memory, never
  # in a public asset, disk-backed HTML intermediate or external QR service.
  class Printable
    NAVY = '0.07 0.18 0.27'.freeze
    RED = '0.61 0.08 0.17'.freeze
    GOLD = '0.72 0.46 0.12'.freeze

    def initialize(gift)
      @gift = gift
    end

    def self.valid_origin?
      # AppDomainUrl supplies a localhost fallback for an empty setting.
      return false if Rails.env.production? && ENV['APP_DOMAIN'].blank?
      uri = URI.parse(Rails.configuration.x.app_base_url.to_s)
      uri.is_a?(URI::HTTP) && uri.host.present? && !uri.userinfo && !uri.query && !uri.fragment &&
        ['', '/'].include?(uri.path) && uri.port.between?(1, 65_535) &&
        (!Rails.env.production? || uri.is_a?(URI::HTTPS))
    rescue URI::InvalidURIError
      false
    end

    def render
      code = Code.reveal(@gift)
      origin = Rails.configuration.x.app_base_url.to_s.chomp('/')
      raise 'Configure HTTPS APP_DOMAIN' unless self.class.valid_origin?
      @pdf = PDF::Core::Renderer.new(PDF::Core::DocumentState.new(compress: true,
        info: { Creator: 'Manchester Makerspace', Producer: 'Manchester Makerspace' }))
      @pdf.start_new_page(size: 'LETTER', layout: :landscape)
      %w[Helvetica Helvetica-Bold Times-Bold Courier-Bold].each_with_index do |name, index|
        @pdf.state.page.fonts[:"F#{index}"] = @pdf.ref!(Type: :Font, Subtype: :Type1,
          BaseFont: name.to_sym, Encoding: :WinAnsiEncoding)
      end

      frame
      watermark
      text(75, 446, 'MANCHESTER MAKERSPACE', 12, 1, NAVY, 2.2)
      text(75, 388, 'Gift Certificate', 51, 2, RED)
      text(76, 344, @gift.months == 1 ? 'One Month Membership' : 'Three Month Membership', 25, 2)
      text(76, 306, 'TO', 10, 1, RED, 1.4)
      draw("#{GOLD} RG 0.65 w 107 301 m 459 301 l S")
      label(76, 265, 'CERTIFICATE NO.')
      label(260, 265, 'PURCHASED')
      text(76, 241, @gift.id.to_s, 16, 1)
      text(260, 241, @gift.purchased_at.in_time_zone('America/New_York').strftime('%B %-d, %Y'), 16, 0)
      label(76, 199, 'REDEMPTION CODE')
      text(76, 165, code, 26, 3, NAVY, 2.5)
      qr("#{origin}/signup#gift=#{code}")
      text(538, 244, 'Scan to register', 15, 1)
      text(519, 220, 'Or enter the code in your portal', 10, 0)
      text(524, 205, 'account under Gift Certificates.', 10, 0)
      text(548, 165, 'No cash value', 11, 1, RED)
      label(76, 132, 'AUTHORIZED BY')
      signer = @gift.authorized_by.presence || 'Manchester Makerspace'
      text(184, 131, signer, [12, 515.0 / signer.length].min.round(2), 0)
      @pdf.render
    end

    private

    def frame
      draw("1 0.984 0.947 rg 32 100 728 412 re f #{NAVY} RG 4 w 32 100 728 412 re S")
      draw("#{GOLD} RG 1 w 39 107 714 398 re S #{RED} RG 0.6 w 44 112 704 388 re S")
      draw("#{GOLD} RG 0.6 w 76 427 m 716 427 l S 490 157 m 490 403 l S")
      [59, 733].product([127, 485]).each do |x, y|
        draw("#{RED} rg #{x} #{y + 4} m #{x + 4} #{y} l #{x} #{y - 4} l #{x - 4} #{y} l f")
      end
      draw("#{GOLD} rg 566 450 63 1 re f 650 450 63 1 re f 640 456 m 645 451 l 640 446 l 635 451 l f")
    end

    # The standard horizontal logo occupies x=106..442. The QR's white
    # quiet zone starts at x=525, on the other side of the divider.
    def watermark
      logo = ChunkyPNG::Image.from_file(Rails.root.join('app/assets/images/makerspace.png').to_s)
      @pdf.min_version(1.4)
      attributes = { Type: :XObject, Subtype: :Image, Width: logo.width, Height: logo.height,
        BitsPerComponent: 8, Interpolate: true }
      mask = @pdf.ref!(attributes.merge(ColorSpace: :DeviceGray))
      mask << logo.pixels.map { |pixel| (ChunkyPNG::Color.a(pixel) * 0.065).round }.pack('C*')
      mask.stream.compress!
      image = @pdf.ref!(attributes.merge(ColorSpace: :DeviceRGB, SMask: mask))
      image << logo.to_rgb_stream
      image.stream.compress!
      @pdf.state.page.xobjects[:Logo] = image
      draw('q 336 0 0 203 106 203 cm /Logo Do Q')
    end

    def label(x, y, value)
      text(x, y, value, 9, 1, RED, 1.1)
    end

    def text(x, y, value, size, font, color = NAVY, tracking = 0)
      encoded = PDF::Core.pdf_object(value.to_s.encode('Windows-1252').b, true)
      draw("#{color} rg BT /F#{font} #{size} Tf #{tracking} Tc #{x} #{y} Td #{encoded} Tj ET")
    end

    def qr(link)
      rows = RQRCode::QRCode.new(link, level: :m).modules
      size = rows.length + 8
      scale = (150.0 / size).round(5)
      draw("q #{scale} 0 0 #{scale} 525 269 cm 1 1 1 rg 0 0 #{size} #{size} re f 0 0 0 rg")
      rows.each_with_index do |row, y|
        row.each_with_index do |dark, x|
          draw("#{x + 4} #{size - y - 5} 1 1 re") if dark
        end
      end
      draw('f Q')
    end

    def draw(command)
      @pdf.add_content(command)
    end
  end
end
