terraform {
  backend "s3" {
    key          = "dev/base.tfstate"
    region       = "eu-north-1"
    encrypt      = true
    use_lockfile = true
  }
}
