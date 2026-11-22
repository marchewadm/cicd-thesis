terraform {
  backend "s3" {
    key          = "dev/application.tfstate"
    region       = "eu-north-1"
    encrypt      = true
    use_lockfile = true
  }
}
