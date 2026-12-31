require 'rails_helper'

RSpec.describe ToolPhotoFile do
  it 'keeps known Slack causes and drops credentials, paths and raw exception messages' do
    sdk = double('Slack')
    allow(described_class).to receive(:client).and_return(sdk)
    allow(sdk).to receive(:files_upload_v2).and_raise(Slack::Web::Api::Errors::SlackError.new(
      'not_in_channel api_key=private Bearer xoxb-private https://signed.example/?secret=value'))
    expect { described_class.upload('jpeg') }.to raise_error(described_class::Unavailable) do |error|
      expect(error.message).to eq('Slack returned not_in_channel. Ask an admin to check bot access to the channel.')
      expect(error.cause).to be_nil
    end
    allow(sdk).to receive(:files_upload_v2).and_raise(Timeout::Error, 'password=private')
    expect { described_class.upload('jpeg') }.to raise_error(described_class::Unavailable, 'Slack timed out. Try again later.')
    allow(sdk).to receive(:files_upload_v2).and_raise(RuntimeError, 'private')
    expect { described_class.upload('jpeg') }.to raise_error(described_class::Unavailable, 'Slack did not confirm the upload.')
  end

  it 'distinguishes missing and incorrectly encoded data before running the decoder' do
    expect { described_class.normalize('') }.to raise_error(described_class::Invalid, /empty/)
    expect { described_class.normalize('??') }.to raise_error(described_class::Invalid, /incorrectly encoded/)
  end

  it 'distinguishes decoder limits without showing its stderr' do
    { 3 => /exceeds 25 megapixels/, 4 => /multiple frames/ }.each do |code, reason|
      allow(Open3).to receive(:capture3).and_return(['', 'private', double(exitstatus: code)])
      expect { described_class.normalize('dGVzdA==') }.to raise_error(described_class::Invalid) do |error|
        expect(error.message).to match(reason)
        expect(error.message).not_to include('private')
      end
    end
  end

  it 'exposes the allocation before the Slack SDK sends bytes and completes a thread upload' do
    sdk = described_class::UploadClient.new(token: 'dummy')
    allow(described_class).to receive(:client).with(described_class::UploadClient).and_return(sdk)
    expect(sdk).to receive(:post).with('files.getUploadURLExternal', hash_including(length: 4))
      .and_return(file_id: 'FCOPY', upload_url: 'https://example.invalid/upload')
    received = []
    connection = double('upload')
    allow(Faraday::Connection).to receive(:new).and_return(connection)
    expect(connection).to receive(:post) do
      expect(received).to eq(['FCOPY'])
    end
    expect(sdk).to receive(:post).with('files.completeUploadExternal',
      hash_including(channel_id: 'C123', thread_ts: '3.14')).and_return('ok' => true, 'files' => [{ 'id' => 'FCOPY' }])
    id = described_class.upload('jpeg', filename: 'ticket-photo.jpg', channel_id: 'C123', thread_ts: '3.14') do |file|
      received << file
    end
    expect(id).to eq('FCOPY')
  end

  it 'checks the Slack owner and normalizes the downloaded PNG, rejecting non-Slack downloads' do
    png = Base64.strict_decode64('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
    file = { 'id' => 'FORIGINAL', 'user' => 'USENDER', 'size' => png.size, 'mimetype' => 'image/png',
      'url_private_download' => 'https://example.invalid/steal' }
    allow(described_class).to receive(:verify).and_return(file)
    expect { described_class.import('FORIGINAL', 'UOTHER') }.to raise_error(described_class::Invalid)
    expect { described_class.import('FORIGINAL', 'USENDER') }.to raise_error(described_class::Unavailable)
    allow(described_class).to receive(:download_bytes).with(file, ['image/png']).and_return(png)
    expect(described_class.import('FORIGINAL', 'USENDER')).to start_with("\xFF\xD8".b)
  end
end
