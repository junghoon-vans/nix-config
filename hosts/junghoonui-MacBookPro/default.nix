{ ... }:

{
  imports = [
    ../common.nix
    ../../modules/hermes.nix
    ../../modules/slack-review.nix
  ];

  workstation = {
    hermes.enable = true;
    slackReview.enable = true;

    languages = {
      gno.enable = true;
      go.enable = true;
      node.enable = true;
      typescript.enable = true;
      python.enable = true;
      rust.enable = true;
      bun.enable = true;
      xml.enable = true;
    };
  };
}
